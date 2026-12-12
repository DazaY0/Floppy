"""Import Jellyfin Playback Reporting TSV backups."""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import NAMESPACE_URL, uuid5

from celery.exceptions import SoftTimeLimitExceeded
from django.db.models import Q
from django.utils import timezone

from app import fork_services_episode, fork_services_movie
from app import fork_services_play_dedupe as play_dedupe
from app.models import (
    Episode,
    Item,
    ItemProviderLink,
    MediaTypes,
    Movie,
    MoviePlay,
    Sources,
    Status,
)
from integrations import import_progress
from integrations.imports.helpers import MediaImportError, decrypt_or_raise
from integrations.jellyfin_client import (
    JellyfinAuthError,
    JellyfinClient,
    JellyfinClientError,
    normalize_jellyfin_guid,
)
from integrations.jellyfin_sync import (
    _PROVIDER_FIELD_ORDER,
    _SOURCE_TO_JELLYFIN_PROVIDER,
)
from integrations.models import ImportRun

logger = logging.getLogger(__name__)

PLAYBACK_REPORTING_SOURCE = "jellyfin-playback-reporting"
LIBRARY_BACKFILL_SOURCE = "jellyfin-library-backfill"
MAX_WARNING_SAMPLES = 20
MIN_COLUMNS = 9
_SERIES_PROVIDER_FIELD_ORDER = ("Tmdb", "Tvdb", "Imdb")
_JELLYFIN_PROVIDER_TO_SOURCE = {
    provider: source for source, provider in _SOURCE_TO_JELLYFIN_PROVIDER.items()
}


class PlaybackReportingRowError(ValueError):
    """Raised when one exported row cannot be normalized."""


@dataclass(frozen=True, slots=True)
class PlaybackReportingRow:
    """One normalized row from Playback Reporting's nine-column TSV export."""

    date_created: datetime
    user_id: str
    item_id: str
    item_type: str
    item_name: str
    playback_method: str
    client_name: str
    device_name: str
    play_duration: int
    line_number: int

    def source_identity(
        self,
        *,
        rowid: str | int | None = None,
        scope: str = "",
    ) -> str:
        """Return a stable identity for this source event.

        TSV backups do not contain SQLite's ``rowid``. The optional argument
        keeps the identity rule explicit for a future supported API adapter.
        """
        if rowid is not None:
            # A rowid is only unique within one server's database. ``scope``
            # is empty for the first connection, whose stored identities
            # predate it, and names the server for every later one.
            if scope:
                return f"{PLAYBACK_REPORTING_SOURCE}:{scope}:rowid:{rowid}"
            return f"{PLAYBACK_REPORTING_SOURCE}:rowid:{rowid}"

        fields = (
            self.date_created.isoformat(),
            self.user_id,
            self.item_id,
            self.item_type,
            self.item_name,
            self.playback_method,
            self.client_name,
            self.device_name,
            str(self.play_duration),
        )
        digest = hashlib.sha256("\x1f".join(fields).encode("utf-8")).hexdigest()
        return f"{PLAYBACK_REPORTING_SOURCE}:hash:{digest}"


@dataclass(frozen=True, slots=True)
class PlaybackReportingParseResult:
    """Parsed rows plus bounded diagnostics for rejected export lines."""

    rows: list[PlaybackReportingRow]
    warnings: list[str]
    rejected_count: int


def _parse_datetime(value: str) -> datetime:
    """Parse Playback Reporting/.NET timestamps and retain their wall time."""
    value = value.strip()
    if not value or (" " not in value and "T" not in value):
        message = "missing or invalid DateCreated"
        raise PlaybackReportingRowError(message)

    if value.endswith("Z"):
        value = f"{value[:-1]}+00:00"

    # Python accepts microseconds up to six digits. .NET's ``fffffff`` can
    # contain seven; truncating the final digit preserves the representable
    # timestamp without changing the second or first six fractional digits.
    match = re.search(r"\.(\d+)(?P<suffix>(?:[+-]\d\d:\d\d)?)$", value)
    if match:
        fraction = match.group(1)[:6].ljust(6, "0")
        value = f"{value[:match.start() + 1]}{fraction}{match.group('suffix')}"

    parsed = datetime.fromisoformat(value.replace(" ", "T", 1))
    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed, timezone.get_default_timezone())
    return parsed


def _append_warning(warnings: list[str], message: str) -> None:
    """Keep diagnostics bounded so a bad export cannot flood task output."""
    if len(warnings) < MAX_WARNING_SAMPLES:
        warnings.append(message)


def _validate_row_fields(
    user_id: str,
    item_id: str,
    item_type: str,
    duration_value: str,
) -> int:
    """Validate structural row fields and return a positive duration."""
    play_duration = int(duration_value)
    if play_duration <= 0:
        message = "PlayDuration must be positive"
        raise PlaybackReportingRowError(message)
    if not user_id or not item_id or not item_type:
        message = "UserId, ItemId, and ItemType are required"
        raise PlaybackReportingRowError(message)
    return play_duration


def parse_tsv(payload: bytes | str) -> PlaybackReportingParseResult:
    """Parse a Playback Reporting export, which has no header row.

    The plugin writes nine tab-separated fields. Item names are not escaped,
    so a literal tab in a title is handled by treating the first four and last
    four columns as structural and joining the middle columns back together.
    """
    if isinstance(payload, bytes):
        try:
            text = payload.decode("utf-8-sig")
        except UnicodeDecodeError as error:
            message = "Playback Reporting export is not valid UTF-8."
            raise MediaImportError(message) from error
    else:
        text = payload.lstrip("\ufeff")

    rows: list[PlaybackReportingRow] = []
    warnings: list[str] = []
    rejected_count = 0

    for line_number, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.rstrip("\r\n")
        if not line.strip():
            continue

        parts = line.split("\t")
        if line_number == 1 and parts[0].strip().casefold() == "datecreated":
            _append_warning(warnings, "Line 1: skipped a Playback Reporting header row.")
            continue
        if len(parts) < MIN_COLUMNS:
            rejected_count += 1
            _append_warning(
                warnings,
                f"Line {line_number}: expected at least 9 tab-separated columns.",
            )
            continue

        date_created, user_id, item_id, item_type = (part.strip() for part in parts[:4])
        item_name = "\t".join(parts[4:-4])
        playback_method, client_name, device_name, duration_value = (
            part.strip() for part in parts[-4:]
        )
        try:
            date_value = _parse_datetime(date_created)
            play_duration = _validate_row_fields(
                user_id,
                item_id,
                item_type,
                duration_value,
            )
        except (TypeError, PlaybackReportingRowError, ValueError) as error:
            rejected_count += 1
            _append_warning(warnings, f"Line {line_number}: {error}.")
            continue

        rows.append(
            PlaybackReportingRow(
                date_created=date_value,
                user_id=user_id,
                item_id=item_id,
                item_type=item_type,
                item_name=item_name,
                playback_method=playback_method,
                client_name=client_name,
                device_name=device_name,
                play_duration=play_duration,
                line_number=line_number,
            ),
        )

    if rejected_count > len(warnings):
        warnings.append(
            f"{rejected_count - len(warnings)} additional malformed or invalid row(s) were skipped."
        )
    return PlaybackReportingParseResult(rows, warnings, rejected_count)


def _provider_candidates(
    item: dict,
    *,
    is_series: bool = False,
) -> list[tuple[str, str]]:
    """Return supported provider IDs in deterministic resolution order."""
    raw_provider_ids = item.get("ProviderIds") or {}
    provider_ids = {
        str(key).casefold(): str(value).strip()
        for key, value in raw_provider_ids.items()
        if value is not None and str(value).strip()
    }
    field_order = _SERIES_PROVIDER_FIELD_ORDER if is_series else _PROVIDER_FIELD_ORDER
    candidates = []
    for provider in field_order:
        value = provider_ids.get(provider.casefold())
        source = _JELLYFIN_PROVIDER_TO_SOURCE.get(provider)
        if value and source:
            candidates.append((source, value))
    return candidates


def _row_from_api(entry: dict) -> PlaybackReportingRow | None:
    """Build a row from one Playback Reporting REST API result entry."""
    try:
        date_value = _parse_datetime(str(entry["date_created"]))
        play_duration = _validate_row_fields(
            str(entry["user_id"]),
            str(entry["item_id"]),
            str(entry["item_type"]),
            str(entry["play_duration"]),
        )
    except (KeyError, PlaybackReportingRowError, TypeError, ValueError):
        return None

    return PlaybackReportingRow(
        date_created=date_value,
        user_id=str(entry["user_id"]),
        item_id=str(entry["item_id"]),
        item_type=str(entry["item_type"]),
        item_name=str(entry.get("item_name") or ""),
        playback_method=str(entry.get("playback_method") or ""),
        client_name=str(entry.get("client_name") or ""),
        device_name=str(entry.get("device_name") or ""),
        play_duration=play_duration,
        line_number=int(entry.get("rowid") or 0),
    )


def _row_from_library_item(
    item: dict,
    *,
    fallback_timestamp: datetime | None = None,
) -> PlaybackReportingRow | None:
    """Synthesize a single-play row from a Jellyfin item's current played state.

    Jellyfin's core API only exposes ``UserData.Played``/``LastPlayedDate``,
    not a per-play log, so this can only ever produce one watch event per
    item regardless of how many times it was actually replayed. When Jellyfin
    marks an item Played without recording ``LastPlayedDate`` (e.g. a manual
    checkmark or migrated library state), fall back to the item's creation or
    premiere date, or ``fallback_timestamp`` when provided.
    """
    user_data = item.get("UserData") or {}
    item_id = str(item.get("Id") or "")
    item_type = str(item.get("Type") or "")
    if not item_id or not item_type:
        return None

    date_value = None
    for raw_candidate in (
        user_data.get("LastPlayedDate"),
        item.get("DateCreated"),
        item.get("PremiereDate"),
    ):
        if not raw_candidate:
            continue
        try:
            date_value = _parse_datetime(str(raw_candidate))
            break
        except PlaybackReportingRowError:
            continue

    if date_value is None:
        date_value = fallback_timestamp
    if date_value is None:
        return None

    return PlaybackReportingRow(
        date_created=date_value,
        user_id="",
        item_id=item_id,
        item_type=item_type,
        item_name=str(item.get("Name") or ""),
        playback_method="",
        client_name="",
        device_name="",
        play_duration=1,
        line_number=0,
    )


def _playback_window(row: PlaybackReportingRow, item: dict) -> tuple[datetime, datetime]:
    """Return when a start-stamped play began and roughly when it stopped.

    A stored play is usually stamped at playback-stop (the webhook, a manual
    log), so this play matches it near its end, not its start. The library
    backfill has no session length (``play_duration`` is a placeholder 1), so
    it falls back to the item's runtime.
    """
    seconds = row.play_duration
    if seconds <= 1:
        runtime_ticks = item.get("RunTimeTicks")
        seconds = runtime_ticks // 10_000_000 if isinstance(runtime_ticks, int) else 0
    return row.date_created, row.date_created + timedelta(seconds=seconds)


def _episode_numbers(item: dict) -> tuple[int, int] | None:
    """Return Jellyfin's season/episode numbers when both are usable."""
    try:
        season_number = int(item.get("ParentIndexNumber"))
        episode_number = int(item.get("IndexNumber"))
    except (TypeError, ValueError):
        return None
    if season_number < 0 or episode_number <= 0:
        return None
    return season_number, episode_number


class JellyfinPlaybackReportingImporter:
    """Replay Playback Reporting rows for one connected Jellyfin user."""

    def __init__(self, user, account):
        """Store the Floppy user and connected Jellyfin account."""
        self.user = user
        self.account = account
        self.counts = {MediaTypes.MOVIE.value: 0, MediaTypes.EPISODE.value: 0}
        self.skipped_count = 0
        self.warnings: list[str] = []

    def import_data(self, payload: bytes | str) -> tuple[dict[str, int], str]:
        """Import rows and return created counts plus human-readable diagnostics."""
        parse_result = parse_tsv(payload)
        self.warnings.extend(parse_result.warnings)
        self.skipped_count = parse_result.rejected_count

        if not self.account or not self.account.is_connected:
            message = "Connect Jellyfin before importing Playback Reporting data."
            raise MediaImportError(message)
        if not self.account.jellyfin_user_id:
            message = "Jellyfin user identity is missing. Reconnect Jellyfin before importing."
            raise MediaImportError(message)

        api_key = decrypt_or_raise(self.account.api_key)
        client = JellyfinClient(
            self.account.base_url,
            api_key,
            self.account.jellyfin_user_id,
        )
        library = self._load_library(client)
        user_id = normalize_jellyfin_guid(self.account.jellyfin_user_id)

        total = len(parse_result.rows)
        for index, row in enumerate(parse_result.rows, start=1):
            import_progress.report(index, total, "Jellyfin Playback Reporting")
            if normalize_jellyfin_guid(row.user_id) != user_id:
                self._skip(f"Line {row.line_number}: row belongs to another Jellyfin user.")
                continue
            self._import_row(row, library)

        self._save_skipped_count()
        if self.skipped_count:
            self.warnings.append(
                f"Playback Reporting skipped {self.skipped_count} row(s); see the details above."
            )
        return self.counts, "\n".join(dict.fromkeys(self.warnings))

    def import_activity_rows(
        self,
        entries: list[dict],
        *,
        library: dict[str, dict] | None = None,
    ) -> tuple[dict[str, int], str, int | None]:
        """Import rows fetched from the Playback Reporting REST API.

        Unlike ``import_data``, ``entries`` come with a stable ``rowid`` from
        the plugin's own database, so each row gets a rowid-based identity
        instead of the TSV path's content hash. Returns counts, warnings, and
        the highest rowid seen (for the caller to persist as a cursor).
        """
        if not self.account or not self.account.is_connected:
            message = "Connect Jellyfin before importing Playback Reporting data."
            raise MediaImportError(message)
        if not self.account.jellyfin_user_id:
            message = "Jellyfin user identity is missing. Reconnect Jellyfin before importing."
            raise MediaImportError(message)

        if library is None:
            api_key = decrypt_or_raise(self.account.api_key)
            client = JellyfinClient(
                self.account.base_url,
                api_key,
                self.account.jellyfin_user_id,
            )
            library = self._load_library(client)
        user_id = normalize_jellyfin_guid(self.account.jellyfin_user_id)

        max_rowid = None
        total = len(entries)
        for index, entry in enumerate(entries, start=1):
            import_progress.report(index, total, "Jellyfin Playback Activity")
            rowid = entry.get("rowid")
            if isinstance(rowid, int):
                max_rowid = rowid if max_rowid is None else max(max_rowid, rowid)

            row = _row_from_api(entry)
            if row is None:
                self._skip(f"Row {rowid}: could not parse Playback Activity entry.")
                continue
            if normalize_jellyfin_guid(row.user_id) != user_id:
                continue
            self._import_row(
                row,
                library,
                source_id=row.source_identity(
                    rowid=rowid,
                    scope=self.account.identity_scope,
                ),
            )

        self._save_skipped_count()
        return self.counts, self.formatted_warnings(), max_rowid

    def import_library_backfill(
        self,
        *,
        library: dict[str, dict] | None = None,
        only_unwatched: bool = False,
    ) -> tuple[dict[str, int], str]:
        """Backfill history from Jellyfin's current Played/LastPlayedDate state.

        Used when the Playback Reporting plugin's API is unavailable, and as a
        one-time gap-fill alongside Playback Reporting (with ``only_unwatched``)
        to catch manually-marked items, split-session watches below 80%, and
        upgraded files whose old ItemId is no longer in the library.
        """
        if not self.account or not self.account.is_connected:
            message = "Connect Jellyfin before importing history."
            raise MediaImportError(message)
        if not self.account.jellyfin_user_id:
            message = "Jellyfin user identity is missing. Reconnect Jellyfin before importing."
            raise MediaImportError(message)

        if library is None:
            api_key = decrypt_or_raise(self.account.api_key)
            client = JellyfinClient(
                self.account.base_url,
                api_key,
                self.account.jellyfin_user_id,
            )
            library = self._load_library(client)
        played_items = [
            item
            for item in library.values()
            if str(item.get("Type", "")).casefold() in ("movie", "episode")
            and (item.get("UserData") or {}).get("Played")
        ]

        fallback_now = timezone.now()
        total = len(played_items)
        for index, item in enumerate(played_items, start=1):
            import_progress.report(index, total, "Jellyfin Watch History")
            item_id = str(item.get("Id") or "")
            row = _row_from_library_item(item, fallback_timestamp=fallback_now)
            if row is None:
                self._skip(f"Item {item_id}: missing a usable last-played date.")
                continue
            self._import_row(
                row,
                library,
                source_id=f"{LIBRARY_BACKFILL_SOURCE}:{item_id}",
                played=True,
                only_unwatched=only_unwatched,
            )

        self._save_skipped_count()
        return self.counts, self.formatted_warnings(backfill=not only_unwatched)

    def formatted_warnings(self, *, backfill: bool = False) -> str:
        """Return deduplicated warning text plus a summary when rows were skipped."""
        warnings = list(self.warnings)
        if self.skipped_count:
            if backfill:
                warnings.append(
                    f"Jellyfin history backfill skipped {self.skipped_count} item(s); "
                    "see the details above."
                )
            else:
                warnings.append(
                    f"Playback Reporting skipped {self.skipped_count} row(s); "
                    "see the details above."
                )
        return "\n".join(dict.fromkeys(warnings))

    def _load_library(self, client: JellyfinClient) -> dict[str, dict]:
        """Hydrate source ItemIds from the connected user's Jellyfin library."""
        try:
            return {
                normalize_jellyfin_guid(item["Id"]): item
                for item in client.iter_library_items()
                if item.get("Id")
            }
        except (JellyfinAuthError, JellyfinClientError) as error:
            message = f"Could not read Jellyfin library: {error}"
            raise MediaImportError(message) from error

    def _is_movie_already_watched(self, candidates: list[tuple[str, str]]) -> bool:
        """Return True if the user already has any watch for one of these movie IDs."""
        query = Q()
        for source, media_id in candidates:
            query |= Q(item__source=source, item__media_id=media_id)
            linked = ItemProviderLink.objects.filter(
                provider=source,
                provider_media_id=media_id,
                provider_media_type=MediaTypes.MOVIE.value,
                item__media_type=MediaTypes.MOVIE.value,
            ).values("item_id")
            query |= Q(item_id__in=linked)
            if source == Sources.IMDB.value:
                query |= Q(item__provider_external_ids__imdb_id=media_id)
            elif source == Sources.TVDB.value:
                query |= Q(item__provider_external_ids__tvdb_id=media_id)
            elif source == Sources.TMDB.value:
                query |= Q(item__provider_external_ids__tmdb_id=media_id)
        if not query:
            return False
        movies = Movie.objects.filter(
            query,
            user=self.user,
            item__media_type=MediaTypes.MOVIE.value,
        )
        return (
            movies.filter(
                Q(status=Status.COMPLETED.value) | Q(end_date__isnull=False)
            ).exists()
            or MoviePlay.objects.filter(movie__in=movies).exists()
        )

    def _is_episode_already_watched(
        self,
        candidates: list[tuple[str, str]],
        episode_numbers: tuple[int, int],
    ) -> bool:
        """Return True if the user already has a watch for this episode."""
        season_number, episode_number = episode_numbers
        identities: set[tuple[str, str]] = set(candidates)
        tv_query = Q()
        for source, media_id in candidates:
            linked = ItemProviderLink.objects.filter(
                provider=source,
                provider_media_id=media_id,
                provider_media_type=MediaTypes.TV.value,
                item__media_type=MediaTypes.TV.value,
            ).values("item_id")
            tv_query |= Q(id__in=linked)
            if source == Sources.IMDB.value:
                tv_query |= Q(provider_external_ids__imdb_id=media_id)
            elif source == Sources.TVDB.value:
                tv_query |= Q(provider_external_ids__tvdb_id=media_id)
            elif source == Sources.TMDB.value:
                tv_query |= Q(provider_external_ids__tmdb_id=media_id)
        if tv_query:
            for resolved_source, resolved_media_id in Item.objects.filter(
                tv_query,
                media_type=MediaTypes.TV.value,
                tv__user=self.user,
            ).values_list("source", "media_id"):
                identities.add((resolved_source, str(resolved_media_id)))

        episode_query = Q()
        for source, media_id in identities:
            episode_query |= Q(item__source=source, item__media_id=media_id)
        if not episode_query:
            return False
        return Episode.objects.filter(
            episode_query,
            related_season__user=self.user,
            item__season_number=season_number,
            item__episode_number=episode_number,
            end_date__isnull=False,
        ).exists()

    def _import_row(
        self,
        row: PlaybackReportingRow,
        library: dict[str, dict],
        *,
        source_id: str | None = None,
        played: bool = False,
        only_unwatched: bool = False,
    ) -> None:
        item = library.get(normalize_jellyfin_guid(row.item_id))
        normalized_type = row.item_type.casefold()
        if item is None:
            self._skip(f"Line {row.line_number}: Jellyfin item {row.item_id} was not found.")
            return
        if normalized_type not in {"movie", "episode"}:
            self._skip(f"Line {row.line_number}: unsupported item type {row.item_type!r}.")
            return
        if str(item.get("Type", "")).casefold() != normalized_type:
            self._skip(f"Line {row.line_number}: Jellyfin item type did not match the export.")
            return

        # Played is authoritative only for the core-library backfill. The
        # library's current Played flag cannot prove a historical session ended.
        if not played:
            runtime_ticks = item.get("RunTimeTicks")
            if not isinstance(runtime_ticks, int) or runtime_ticks <= 0:
                self._skip(f"Line {row.line_number}: Jellyfin runtime was missing or invalid.")
                return
            if row.play_duration * 10_000_000 * 5 < runtime_ticks * 4:
                self._skip(f"Line {row.line_number}: session was below 80% of runtime.")
                return

        candidates = _provider_candidates(item)
        series_item = None
        episode_numbers = None
        if normalized_type == "episode":
            series_item = library.get(normalize_jellyfin_guid(item.get("SeriesId")))
            episode_numbers = _episode_numbers(item)
            if series_item is None or str(series_item.get("Type", "")).casefold() != "series":
                self._skip(f"Line {row.line_number}: parent Jellyfin series was not found.")
                return
            if episode_numbers is None:
                self._skip(f"Line {row.line_number}: season/episode numbers were invalid.")
                return
            candidates = _provider_candidates(series_item, is_series=True)

        if not candidates:
            self._skip(f"Line {row.line_number}: no supported provider ID was found.")
            return

        source_id = source_id or row.source_identity()
        if only_unwatched:
            if normalized_type == "movie" and self._is_movie_already_watched(candidates):
                return
            if normalized_type == "episode" and self._is_episode_already_watched(
                candidates, episode_numbers
            ):
                return

        window = _playback_window(row, item)
        last_error: Exception | None = None
        for source, media_id in candidates:
            try:
                if normalized_type == "movie":
                    self._import_movie(
                        row,
                        media_id,
                        source,
                        source_id,
                        window,
                        only_unwatched=only_unwatched,
                    )
                else:
                    self._import_episode(
                        row,
                        media_id,
                        source,
                        source_id,
                        episode_numbers,
                        window,
                        only_unwatched=only_unwatched,
                    )
            except SoftTimeLimitExceeded:
                raise
            except Exception as error:  # provider metadata failures try the next candidate
                last_error = error
                continue
            else:
                return

        logger.warning(
            "Playback Reporting row %s could not be imported: %s",
            row.line_number,
            last_error,
        )
        self._skip(f"Line {row.line_number}: could not resolve metadata ({last_error}).")

    def _import_movie(
        self,
        row: PlaybackReportingRow,
        media_id: str,
        source: str,
        source_id: str,
        window: tuple[datetime, datetime],
        *,
        only_unwatched: bool = False,
    ) -> None:
        if MoviePlay.objects.filter(
            movie__user=self.user,
            external_id=source_id,
        ).exists():
            if not only_unwatched:
                self._skip(f"Line {row.line_number}: already imported.")
            return

        # The same play may already have been recorded by the Jellyfin webhook
        # (#1162), which timestamps a play at playback-stop while this import
        # uses playback-start, so the two rows never share an external_id.
        known = play_dedupe.existing_movie_play_times(
            self.user,
            media_ids=[media_id],
            source=source,
        )
        duplicate = any(known.is_duplicate(media_id, moment) for moment in window)
        if duplicate:
            if not only_unwatched:
                self._skip(f"Line {row.line_number}: duplicate of an existing play.")
            return

        movie = fork_services_movie.resolve_or_create_movie(self.user, media_id, source)
        movie_item = getattr(movie, "item", None)
        if only_unwatched and (
            movie.status == Status.COMPLETED.value or movie.plays.exists()
        ):
            return
        if movie_item is not None and (
            movie_item.source != source or str(movie_item.media_id) != str(media_id)
        ):
            resolved_known = play_dedupe.existing_movie_play_times(
                self.user,
                media_ids=[str(movie_item.media_id)],
                source=movie_item.source,
            )
            if any(
                resolved_known.is_duplicate(str(movie_item.media_id), moment)
                for moment in window
            ):
                if not only_unwatched:
                    self._skip(f"Line {row.line_number}: duplicate of an existing play.")
                return
        import_run_id = import_progress.get_current_import_run_id()
        if import_run_id and movie.import_run_id != import_run_id:
            movie.import_run_id = import_run_id
            movie.save(update_fields=["import_run"])
        _, created = movie.watch(
            row.date_created, external_id=source_id, entry_source="jellyfin",
        )
        if created:
            self.counts[MediaTypes.MOVIE.value] += 1
        elif not only_unwatched:
            self._skip(f"Line {row.line_number}: already imported.")

    def _import_episode(
        self,
        row: PlaybackReportingRow,
        media_id: str,
        source: str,
        source_id: str,
        episode_numbers: tuple[int, int] | None,
        window: tuple[datetime, datetime],
        *,
        only_unwatched: bool = False,
    ) -> None:
        if episode_numbers is None:
            self._skip(f"Line {row.line_number}: season/episode numbers were invalid.")
            return
        season_number, episode_number = episode_numbers
        operation_id = uuid5(NAMESPACE_URL, source_id)
        if Episode.objects.filter(watch_operation_id=operation_id).exists():
            if not only_unwatched:
                self._skip(f"Line {row.line_number}: already imported.")
            return

        # The same play may already have been recorded by the Jellyfin webhook
        # (#1162), which timestamps a play at playback-stop while this import
        # uses playback-start, so the two rows never share a watch_operation_id.
        known = play_dedupe.existing_episode_play_times(
            self.user,
            media_ids=[media_id],
            source=source,
        )
        key = (media_id, season_number, episode_number)
        duplicate = any(known.is_duplicate(key, moment) for moment in window)
        if duplicate:
            if not only_unwatched:
                self._skip(f"Line {row.line_number}: duplicate of an existing play.")
            return

        season = fork_services_episode.resolve_or_create_season(
            self.user,
            media_id,
            source,
            season_number,
        )
        season_item = getattr(season, "item", None)
        if (
            only_unwatched
            and getattr(season, "pk", None) is not None
            and Episode.objects.filter(
                related_season=season,
                item__episode_number=episode_number,
                end_date__isnull=False,
            ).exists()
        ):
            return
        if season_item is not None and (
            season_item.source != source or str(season_item.media_id) != str(media_id)
        ):
            resolved_known = play_dedupe.existing_episode_play_times(
                self.user,
                media_ids=[str(season_item.media_id)],
                source=season_item.source,
            )
            resolved_key = (str(season_item.media_id), season_number, episode_number)
            if any(resolved_known.is_duplicate(resolved_key, moment) for moment in window):
                if not only_unwatched:
                    self._skip(f"Line {row.line_number}: duplicate of an existing play.")
                return
        result = season.watch(
            episode_number,
            row.date_created,
            watch_operation_id=operation_id,
            entry_source="jellyfin",
        )
        if result.created:
            self.counts[MediaTypes.EPISODE.value] += 1
        elif not only_unwatched:
            self._skip(f"Line {row.line_number}: already imported.")

    def _skip(self, message: str) -> None:
        self.skipped_count += 1
        _append_warning(self.warnings, message)

    def _save_skipped_count(self) -> None:
        import_run_id = import_progress.get_current_import_run_id()
        if import_run_id:
            ImportRun.objects.filter(id=import_run_id).update(
                skipped_count=self.skipped_count,
            )


def importer(file, user, mode, account_id=None):
    """Import a Playback Reporting TSV for one of the user's Jellyfin accounts."""
    del mode  # Playback Reporting identities make repeated uploads idempotent.
    payload = file.read() if hasattr(file, "read") else file
    accounts = user.jellyfin_accounts.all()
    if account_id is not None:
        account = accounts.filter(id=account_id).first()
    else:
        # A queued message from before multiple connections names no account;
        # it is unambiguous only when the user has exactly one.
        only = list(accounts[:2])
        account = only[0] if len(only) == 1 else None
    return JellyfinPlaybackReportingImporter(user, account).import_data(payload)
