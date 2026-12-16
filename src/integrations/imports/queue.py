"""Import watch history, ratings, watchlist items, and comments from a Queue CSV export.

Queue (queue.co) exports a flat CSV with columns:
``action,title,m_updated_at,comment``.

Queue reaction labels map to preset 0-10 scores (``DISLIKE=3``, ``MEH=5``,
``LIKE=8``, ``LOVE=10``) and ``Completed`` status; watchlist/progress/other
actions leave ``score`` unset. Comments are preserved in ``notes``.
"""

import io
import logging
from collections import defaultdict
from csv import DictReader
from datetime import UTC, datetime
from decimal import Decimal

import requests
from billiard.exceptions import SoftTimeLimitExceeded
from django.conf import settings
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime

import app
import app.providers
from app.models import MediaTypes, Sources, Status
from app.providers import services
from app.services import grouped_anime
from integrations import import_progress
from integrations.imports import helpers
from integrations.imports.helpers import MediaImportError, MediaImportUnexpectedError
from integrations.imports.trakt import TraktMetadataResolverMixin
from integrations.matching import normalize_title

logger = logging.getLogger(__name__)

ACTION_STATUS_MAP = {
    "LOVE": Status.COMPLETED.value,
    "LIKE": Status.COMPLETED.value,
    "MEH": Status.COMPLETED.value,
    "DISLIKE": Status.COMPLETED.value,
    "WATCHED": Status.COMPLETED.value,
    "QUEUE": Status.PLANNING.value,
    "WATCHING": Status.IN_PROGRESS.value,
    "DROPPED": Status.DROPPED.value,
    "PAUSED": Status.PAUSED.value,
}

ACTION_SCORE_MAP = {
    "DISLIKE": Decimal(3),
    "MEH": Decimal(5),
    "LIKE": Decimal(8),
    "LOVE": Decimal(10),
}

_STATUS_PRECEDENCE = {
    Status.COMPLETED.value: 5,
    Status.IN_PROGRESS.value: 4,
    Status.PAUSED.value: 3,
    Status.DROPPED.value: 2,
    Status.PLANNING.value: 1,
}

_MIN_UTC = datetime.min.replace(tzinfo=UTC)


def _decode_csv(file):
    """Decode an uploaded CSV file's bytes, tolerating non-UTF-8 exports."""
    raw_file = file.read()
    if isinstance(raw_file, str):
        text = raw_file
    else:
        try:
            text = raw_file.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw_file.decode("latin-1")
    return io.StringIO(text, newline="")


def _parse_queue_timestamp(value):
    """Parse a Queue ``m_updated_at`` timestamp into an aware UTC datetime."""
    text = (value or "").strip()
    if not text:
        return None

    parsed = parse_datetime(text)
    if parsed is None:
        parsed_date = parse_date(text)
        if parsed_date is None:
            return None
        parsed = datetime(
            parsed_date.year,
            parsed_date.month,
            parsed_date.day,
            tzinfo=UTC,
        )

    if timezone.is_naive(parsed):
        return timezone.make_aware(parsed, UTC)
    return parsed.astimezone(UTC)


def _normalize_row(row):
    """Return a row dict with lowercased, stripped keys."""
    return {
        key.strip().lower(): value
        for key, value in row.items()
        if key is not None
    }


def _match_rank(result):
    """Rank exact-title TMDB multi-search candidates by popularity signals."""
    return (
        int(result.get("vote_count") or 0),
        float(result.get("popularity") or 0),
    )


def _pick_exact_multi_match(results, title):
    """Return the highest-ranked movie/TV result matching ``title`` exactly."""
    normalized_title = normalize_title(title)
    if not normalized_title:
        return None

    candidates = []
    for result in results or ():
        if result.get("media_type") not in {
            MediaTypes.MOVIE.value,
            MediaTypes.TV.value,
        }:
            continue
        result_titles = (
            result.get("title"),
            result.get("original_title"),
            result.get("localized_title"),
        )
        if any(
            candidate and normalize_title(candidate) == normalized_title
            for candidate in result_titles
        ):
            candidates.append(result)

    if not candidates:
        return None
    return max(candidates, key=_match_rank)


class QueueImporter(TraktMetadataResolverMixin):
    """Import movies, TV shows, watchlist entries, and comments from Queue CSV."""

    def __init__(self, file, user, mode):
        """Bind the importer to an uploaded CSV file, user, and import mode."""
        self.file = file
        self.user = user
        self.mode = mode
        self.warnings = []

        self.anime_router = grouped_anime.AnimeRouteResolver(user)
        self.provider_tv_checked = set()
        self.existing_media = helpers.get_existing_media(user)
        self.deleted_media = helpers.get_deleted_media(user)

        self.to_delete = defaultdict(lambda: defaultdict(set))
        self.bulk_media = defaultdict(list)

        self._resolve_cache = {}
        self._seen_targets = set()

        logger.info(
            "Initialized Queue CSV importer for user %s with mode %s",
            user.username,
            mode,
        )

    def _load_entries(self):
        """Parse and deduplicate CSV rows by normalized title."""
        decoded_lines = _decode_csv(self.file)
        reader = DictReader(decoded_lines)
        headers = {
            header.strip().lower()
            for header in (reader.fieldnames or ())
            if header is not None
        }
        if not {"action", "title"}.issubset(headers):
            msg = "Invalid Queue CSV: missing required 'action' and 'title' columns."
            raise MediaImportError(msg)

        grouped = defaultdict(list)
        for raw_row in reader:
            row = _normalize_row(raw_row)
            title = (row.get("title") or "").strip()
            if not title:
                continue

            action = (row.get("action") or "").strip().upper()
            status = ACTION_STATUS_MAP.get(action)
            if status is None:
                self.warnings.append(
                    f"{title}: unrecognized Queue action '{action}', skipped.",
                )
                continue

            updated_at = _parse_queue_timestamp(row.get("m_updated_at"))
            comment = (row.get("comment") or "").strip()
            key = normalize_title(title) or title.casefold()
            grouped[key].append(
                {
                    "title": title,
                    "status": status,
                    "score": ACTION_SCORE_MAP.get(action),
                    "updated_at": updated_at,
                    "comment": comment,
                },
            )

        entries = []
        for rows in grouped.values():
            winner = max(
                rows,
                key=lambda item: (
                    _STATUS_PRECEDENCE.get(item["status"], 0),
                    item["updated_at"] or _MIN_UTC,
                ),
            )
            if len(rows) > 1:
                self.warnings.append(
                    f"{winner['title']}: appeared {len(rows)} times in the Queue CSV "
                    "(no year or ID is exported); imported the top TMDB match once.",
                )
            merged_comments = list(
                dict.fromkeys(item["comment"] for item in rows if item["comment"]),
            )
            entries.append(
                {
                    "title": winner["title"],
                    "status": winner["status"],
                    "score": winner["score"],
                    "updated_at": winner["updated_at"],
                    "comment": "\n\n".join(merged_comments),
                },
            )
        return entries

    def _resolve_title(self, title):
        """Resolve a Queue title to ``(media_type, tmdb_id)`` via TMDB multi-search."""
        cache_key = normalize_title(title) or title.casefold()
        if cache_key in self._resolve_cache:
            return self._resolve_cache[cache_key]

        response = app.providers.tmdb.search_multi(title, page=1, language="en-US")
        match = _pick_exact_multi_match(response.get("results", []), title)

        if match is None and (settings.TMDB_LANG or "").lower() != "en-us":
            fallback_response = app.providers.tmdb.search_multi(
                title,
                page=1,
                language=None,
            )
            match = _pick_exact_multi_match(
                fallback_response.get("results", []),
                title,
            )

        if match is None:
            self.warnings.append(
                f"{title}: no matching movie or TV show found on {Sources.TMDB.label}.",
            )
            self._resolve_cache[cache_key] = None
            return None

        resolved = (match["media_type"], str(match["media_id"]))
        self._resolve_cache[cache_key] = resolved
        return resolved

    def _process_entry(self, entry):
        """Resolve one Queue entry and queue its Movie or TV row for bulk insert."""
        if helpers.watchlist_only.get() and entry["status"] != Status.PLANNING.value:
            return

        title = entry["title"]
        resolved = self._resolve_title(title)
        if resolved is None:
            return

        media_type, tmdb_id = resolved
        if (media_type, tmdb_id) in self._seen_targets:
            self.warnings.append(
                f"{title}: matched the same {Sources.TMDB.label} {media_type} "
                f"({tmdb_id}) as another row, skipped.",
            )
            return

        if media_type == MediaTypes.TV.value:
            self._adopt_provider_tv(tmdb_id, title)

        if not helpers.should_process_media(
            self.existing_media,
            self.to_delete,
            media_type,
            Sources.TMDB.value,
            tmdb_id,
            self.mode,
            deleted_media=self.deleted_media,
        ):
            return

        metadata = self._get_metadata(media_type, tmdb_id, title)
        if not metadata:
            return

        anime_bucket = None
        if media_type == MediaTypes.TV.value:
            anime_bucket = self._anime_bucket_for_show(tmdb_id, metadata)
            if anime_bucket == "skip":
                self.warnings.append(
                    f"{metadata.get('title') or title}: tracked as anime on "
                    f"{Sources.MAL.label}; skipped so it is not also imported into TV.",
                )
                return

        item = self._get_or_create_item(
            media_type,
            tmdb_id,
            metadata,
            library_media_type=anime_bucket,
        )

        status = entry["status"]
        updated_at = entry["updated_at"]
        end_date = updated_at if status == Status.COMPLETED.value else None
        start_date = updated_at if status == Status.IN_PROGRESS.value else None

        if media_type == MediaTypes.MOVIE.value:
            media_obj = app.models.Movie(
                item=item,
                user=self.user,
                status=status,
                score=entry["score"],
                progress=1 if status == Status.COMPLETED.value else 0,
                start_date=start_date,
                end_date=end_date,
                notes=entry["comment"],
            )
        else:
            media_obj = app.models.TV(
                item=item,
                user=self.user,
                status=status,
                score=entry["score"],
                notes=entry["comment"],
            )
            if status == Status.COMPLETED.value and updated_at is not None:
                media_obj._pending_end_date = updated_at

        if updated_at is not None:
            media_obj._history_date = updated_at

        self.bulk_media[media_type].append(media_obj)
        self._seen_targets.add((media_type, tmdb_id))

    def _finish_completed_shows(self, tv_rows):
        """Fan out seasons/episodes for TV shows imported directly as Completed."""
        for tv_obj in tv_rows:
            if not tv_obj.pk or tv_obj.status != Status.COMPLETED.value:
                continue
            try:
                tv_obj._completed()
            except (
                services.ProviderAPIError,
                requests.exceptions.RequestException,
                KeyError,
                TypeError,
                ValueError,
            ) as error:
                logger.warning(
                    "Skipping completion fan-out due to missing metadata for %s: %s",
                    tv_obj.item.media_id,
                    error,
                )

    def import_data(self):
        """Import all entries from the uploaded Queue CSV."""
        entries = self._load_entries()
        total = len(entries)

        for index, entry in enumerate(entries, start=1):
            import_progress.report(index, total, "Queue")
            try:
                self._process_entry(entry)
            except MediaImportError:
                raise
            except services.ProviderAPIError as error:
                logger.warning(
                    "Error processing Queue entry %s: %s",
                    entry["title"],
                    error,
                )
                self.warnings.append(
                    f"Error processing entry: {entry['title']} - {error}",
                )
            except SoftTimeLimitExceeded:
                logger.warning(
                    "Queue import for %s hit the time limit at entry %s/%s",
                    self.user.username,
                    index,
                    total,
                )
                self.warnings.append(
                    "Import stopped partway through because it was taking too "
                    "long. Run the import again to pick up the remaining entries.",
                )
                break
            except Exception as error:
                error_msg = f"Error processing entry: {entry['title']}"
                raise MediaImportUnexpectedError(error_msg) from error

        helpers.cleanup_existing_media(self.to_delete, self.user)
        helpers.bulk_create_media(self.bulk_media, self.user)
        self._finish_completed_shows(
            self.bulk_media.get(MediaTypes.TV.value, ()),
        )

        imported_counts = {
            media_type: len(media_list)
            for media_type, media_list in self.bulk_media.items()
        }
        deduplicated_messages = "\n".join(dict.fromkeys(self.warnings))
        return imported_counts, deduplicated_messages


def importer(file, user, mode):
    """Import media from a Queue CSV export."""
    if not app.providers.tmdb.enabled(user):
        msg = (
            "TMDB is not configured. Add your TMDB API key in Settings → "
            "Metadata providers before importing Queue data."
        )
        raise MediaImportError(msg)
    return QueueImporter(file, user, mode).import_data()
