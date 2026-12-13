"""Nintendo Switch importer for played games and hours played.

Uses the Nintendo Store (``com.nintendo.znej``) ``play_histories`` endpoint,
which returns Switch (``HAC``) and Switch 2 (``BEE``) titles with cumulative
minute-level play duration and first/last played timestamps.

Like PlayStation Network, Nintendo reports lifetime totals per title ID, so
each sync remembers the total it saw (:class:`PlaytimeSnapshot`) and logs the
difference as a new, dated play entry. Existing entries are never edited.
Switch and Switch 2 releases that resolve to the same IGDB game are aggregated
before writing, and any unmatched title queues for manual remapping under
Matching review.
"""

import logging
import re
from collections import defaultdict
from datetime import timedelta

from billiard.exceptions import SoftTimeLimitExceeded
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

import app
from app.log_safety import exception_summary, redact_secrets
from app.models import MediaTypes, Sources, Status
from app.providers import services
from integrations import (
    connection_health,
    external_references,
    import_progress,
    nintendo_api,
)
from integrations.imports import helpers, title_matching
from integrations.imports.helpers import MediaImportError
from integrations.models import (
    ExternalReferenceReviewStatus,
    NintendoAccount,
    PlaytimeSnapshot,
)

logger = logging.getLogger(__name__)

IMPORT_NOTE = "Imported from Nintendo Switch"
RECENTLY_PLAYED_DAYS = 14
SNAPSHOT_SOURCE = "nintendo"
SYNC_EVERY_HOURS = 3
MAX_ERROR_MESSAGE_LENGTH = 500
SUPPORTED_MODES = frozenset({"new", "overwrite"})

# Nintendo store titles append platform/edition suffixes IGDB omits
# ("The Legend of Zelda: Tears of the Kingdom - Nintendo Switch 2 Edition").
STORE_SUFFIX_RE = re.compile(
    r"\s*(?:"
    r"\([^)]*\)"
    r"|(?:[" + title_matching.DASHES + r":]\s*|\bfor\s+|\s)"
    r"nintendo\s+switch(?:\s*2)?(?:\s+edition)?"
    r")\s*$",
    re.IGNORECASE,
)
SPACE_BEFORE_PUNCTUATION_RE = re.compile(r"\s+([:,!?])")


def _safe_message(message):
    """Return a message fit to persist on the account and show to the user."""
    scrubbed = redact_secrets(str(message)).strip()
    if len(scrubbed) > MAX_ERROR_MESSAGE_LENGTH:
        return scrubbed[: MAX_ERROR_MESSAGE_LENGTH - 1].rstrip() + "…"
    return scrubbed


def _normalize_name(name):
    """Replace Nintendo store characters that never appear in IGDB names."""
    name = title_matching.TRADEMARK_RE.sub(" ", name)
    return SPACE_BEFORE_PUNCTUATION_RE.sub(r"\1", " ".join(name.split()))


def _search_names(name):
    """Yield search candidates for a Nintendo store title, most faithful first."""
    return title_matching.search_names(_normalize_name(name), STORE_SUFFIX_RE)


def importer(identifier, user, mode):
    """Import the user's played games from their connected Nintendo account."""
    return NintendoImporter(user, mode).import_data()


class NintendoImporter:
    """Import played games and hours played from Nintendo Switch."""

    def __init__(self, user, mode):
        """Initialize the importer and validate account access."""
        if mode not in SUPPORTED_MODES:
            msg = (
                f"Unsupported Nintendo import mode {mode!r}. "
                f"Choose one of: {', '.join(sorted(SUPPORTED_MODES))}."
            )
            raise MediaImportError(msg)

        self.user = user
        self.mode = mode
        self.warnings = []

        try:
            self.account = user.nintendo_account
        except NintendoAccount.DoesNotExist as error:
            msg = "Connect Nintendo Switch before importing"
            raise MediaImportError(msg) from error

        if not self.account.session_token:
            msg = "Connect Nintendo Switch before importing"
            raise MediaImportError(msg)

        try:
            self.session_token = helpers.decrypt_or_raise(self.account.session_token)
        except MediaImportError as decrypt_error:
            self._mark_failed(str(decrypt_error), auth=True)
            raise

        self.existing_media = helpers.get_existing_media(user)
        self.deleted_media = helpers.get_deleted_media(user)
        self.to_update_meta = []
        self.snapshots = {
            snapshot.media_id: snapshot
            for snapshot in PlaytimeSnapshot.objects.filter(
                user=user,
                source=SNAPSHOT_SOURCE,
            )
        }
        self.sync_time = timezone.now()
        self.previous_sync_at = self.account.last_sync_at
        self.created = 0
        self.unchanged = 0
        self.baseline = 0
        self.bulk_media = defaultdict(list)
        self.lookup_failures = 0
        self.provider_failures = 0
        self.first_failure = ""

        logger.info(
            "Initialized Nintendo importer for user %s with mode %s",
            user.username,
            mode,
        )

    def import_data(self):
        """Import the account's played Nintendo Switch titles."""
        try:
            titles = nintendo_api.get_played_games(self.session_token)
        except MediaImportError as error:
            self._mark_failed(
                str(error),
                auth=isinstance(error, helpers.ConnectionAuthError),
            )
            raise
        except Exception as error:
            logger.exception(
                "Nintendo library fetch failed for user %s",
                self.user.username,
            )
            msg = (
                "Nintendo import failed while fetching your play history "
                f"({exception_summary(error)}). Check the logs for details."
            )
            self._mark_failed(msg, auth=False)
            raise MediaImportError(msg) from error

        if not titles:
            logger.info("No Nintendo titles found for user %s", self.user.username)
            self._mark_synced()
            return {}, "\n".join(dict.fromkeys(self.warnings))

        total = len(titles)
        aggregated = {}
        for index, title in enumerate(titles, start=1):
            import_progress.report(index, total, "Nintendo")
            try:
                self._process_title(title, aggregated)
            except SoftTimeLimitExceeded:
                logger.warning(
                    "Nintendo import for %s hit the time limit at entry %s/%s",
                    self.user.username,
                    index,
                    total,
                )
                self.warnings.append(
                    "Import stopped partway through because it was taking too "
                    "long. Run the import again to pick up the remaining games.",
                )
                break

        for media_id, aggregate in aggregated.items():
            self._store_game(media_id, aggregate)

        matched = len(aggregated)
        logger.info(
            "Nintendo: %d titles, %d matched, %d lookup failures (%d provider errors)",
            total,
            matched,
            self.lookup_failures,
            self.provider_failures,
        )

        if not matched and self.lookup_failures:
            if self.provider_failures == self.lookup_failures:
                msg = (
                    f"Could not reach {Sources.IGDB.label}: all "
                    f"{self.lookup_failures} of {total} Nintendo titles failed to "
                    f"look up. Check the {Sources.IGDB.label} credentials on "
                    f"this instance."
                )
            else:
                msg = (
                    f"All {self.lookup_failures} of {total} Nintendo titles failed "
                    f"to import. First error: {self.first_failure}"
                )
            self._mark_failed(msg, auth=False)
            raise MediaImportError(msg)

        with transaction.atomic():
            helpers.bulk_create_media(self.bulk_media, self.user)
            self._save_snapshots()

        if self.to_update_meta:
            app.models.Item.objects.bulk_update(
                self.to_update_meta,
                fields=["title", "image"],
            )

        self._mark_synced()

        imported_counts = {
            media_type: len(media_list)
            for media_type, media_list in self.bulk_media.items()
        }
        imported_counts["created"] = self.created
        imported_counts["skipped"] = self.unchanged
        imported_counts["baseline"] = self.baseline
        logger.info(
            "Nintendo import completed for user %s: %s",
            self.user.username,
            imported_counts,
        )
        return imported_counts, "\n".join(dict.fromkeys(self.warnings))

    def _mark_synced(self):
        """Record a successful sync on the account row."""
        self.account.last_sync_at = timezone.now()
        connection_health.record_success(self.account, extra_fields=["last_sync_at"])

    def _mark_failed(self, message, *, auth):
        """Store a scrubbed failure; only rejected credentials mark it broken."""
        connection_health.record_failure(
            self.account,
            _safe_message(message),
            auth=auth,
        )

    def _record_failure(self, detail):
        """Count a title that couldn't be processed, keeping the first reason."""
        self.lookup_failures += 1
        if not self.first_failure:
            self.first_failure = detail

    def _process_title(self, title, aggregated):
        """Match a Nintendo title to IGDB and fold it into the aggregate."""
        title_id = title["title_id"]
        name = title["name"] or f"Unknown Game {title_id}"

        reference = external_references.lookup_nintendo_reference(
            self.user,
            self.account,
            title_id,
        )
        decision = external_references.saved_decision(reference)
        if decision and decision["ignored"]:
            logger.debug(
                "Skipping ignored Nintendo title %s (titleId: %s)",
                name,
                title_id,
            )
            return

        target = decision["target"] if decision else None
        if target is not None:
            igdb_game = {
                "media_id": target.media_id,
                "title": target.title,
                "image": target.image,
            }
        else:
            try:
                igdb_game = self._match_with_igdb(name)
            except services.ProviderAPIError as e:
                logger.warning(
                    "IGDB lookup failed for Nintendo title %s: %s",
                    name,
                    exception_summary(e),
                )
                detail = f"{Sources.IGDB.label} error: {_safe_message(e)}"
                self.warnings.append(f"{name} ({title_id}): {detail}")
                self._record_failure(f"{name}: {detail}")
                self.provider_failures += 1
                return
            except SoftTimeLimitExceeded:
                raise
            except Exception as e:
                logger.exception(
                    "Failed to process Nintendo title %s (%s)",
                    name,
                    title_id,
                )
                detail = exception_summary(e)
                self.warnings.append(f"{name} ({title_id}): {detail}")
                self._record_failure(f"{name}: {detail}")
                return

            if not igdb_game:
                external_references.save_observation(
                    self.user,
                    "nintendo",
                    external_references.nintendo_source_account(self.account),
                    "nintendo_title_id",
                    title_id,
                    MediaTypes.GAME.value,
                    matched_item=None,
                    metadata={"title": name},
                    needs_review=True,
                )
                logger.debug(
                    "Skipping Nintendo title %s (titleId: %s) - no IGDB match found",
                    name,
                    title_id,
                )
                self.warnings.append(
                    f"{name} ({title_id}): Couldn't find a match in {Sources.IGDB.label}",
                )
                return

            if (
                reference is not None
                and reference.review_status
                == ExternalReferenceReviewStatus.NEEDS_REVIEW.value
            ):
                reference.delete()

        media_id = str(igdb_game["media_id"])
        aggregate = aggregated.setdefault(
            media_id,
            {
                "title": igdb_game["title"],
                "image": igdb_game["image"],
                "minutes": 0,
                "first_played": None,
                "last_played": None,
            },
        )
        aggregate["minutes"] += title["minutes"]
        first_played = title.get("first_played")
        if first_played and (
            aggregate["first_played"] is None
            or first_played < aggregate["first_played"]
        ):
            aggregate["first_played"] = first_played
        last_played = title.get("last_played")
        if last_played and (
            aggregate["last_played"] is None
            or last_played > aggregate["last_played"]
        ):
            aggregate["last_played"] = last_played

    def _store_game(self, media_id, aggregate):
        """Log the playtime a set of Nintendo titles added since the last sync."""
        minutes = aggregate["minutes"]
        snapshot = self.snapshots.get(media_id)
        previous = snapshot.minutes if snapshot else None
        previous_sync = snapshot.seen_at if snapshot else None
        self._remember(media_id, max(minutes, previous or 0))

        if media_id in self.deleted_media[MediaTypes.GAME.value][Sources.IGDB.value]:
            logger.debug(
                "Skipping deleted Nintendo game: %s (%s) - deleted locally",
                aggregate["title"],
                media_id,
            )
            return

        existing = self.existing_media[MediaTypes.GAME.value][Sources.IGDB.value].get(
            media_id,
        )
        if existing:
            item = existing.item
            item.title = aggregate["title"]
            item.image = aggregate["image"]
            self.to_update_meta.append(item)

        last_played = self._aware(aggregate["last_played"])
        if previous is None:
            gap = self._gap_since_last_sync(existing, minutes, last_played)
            if gap:
                start_date = self.previous_sync_at
                end_date = (
                    last_played
                    if start_date <= last_played <= self.sync_time
                    else self.sync_time
                )
                logged = gap
            elif existing or not self.account.import_existing_playtime:
                self.baseline += 1
                return
            else:
                start_date = self._aware(aggregate["first_played"])
                end_date = last_played
                logged = minutes
        elif minutes > previous:
            start_date = previous_sync
            end_date = (
                last_played
                if last_played and start_date <= last_played <= self.sync_time
                else self.sync_time
            )
            logged = minutes - previous
        else:
            self.unchanged += 1
            return

        if start_date and end_date and start_date > end_date:
            start_date, end_date = end_date, start_date

        item, _ = app.models.Item.objects.get_or_create(
            media_id=media_id,
            source=Sources.IGDB.value,
            media_type=MediaTypes.GAME.value,
            defaults={"title": aggregate["title"], "image": aggregate["image"]},
        )
        self.created += 1
        self.bulk_media[MediaTypes.GAME.value].append(
            app.models.Game(
                item=item,
                user=self.user,
                status=self._determine_game_status(logged, last_played),
                score=None,
                progress=logged,
                notes=IMPORT_NOTE,
                start_date=start_date,
                end_date=end_date,
            ),
        )

    def _gap_since_last_sync(self, existing, minutes, last_played):
        """Return minutes played since the last sync for an already-tracked game."""
        if not existing or not self.previous_sync_at or not last_played:
            return 0
        if last_played <= self.previous_sync_at:
            return 0
        tracked = (
            app.models.Game.objects.filter(user=self.user, item=existing.item)
            .aggregate(total=Sum("progress"))["total"]
            or 0
        )
        gap = minutes - tracked
        return gap if 0 < gap <= tracked else 0

    @staticmethod
    def _aware(value):
        """Return a timezone-aware datetime, leaving None alone."""
        if value is not None and timezone.is_naive(value):
            return timezone.make_aware(value)
        return value

    def _remember(self, media_id, minutes):
        """Record the total Nintendo reported for a game, as of this sync."""
        snapshot = self.snapshots.get(media_id)
        if snapshot:
            snapshot.minutes = minutes
            snapshot.seen_at = self.sync_time
        else:
            self.snapshots[media_id] = PlaytimeSnapshot(
                user=self.user,
                source=SNAPSHOT_SOURCE,
                media_id=media_id,
                minutes=minutes,
                seen_at=self.sync_time,
            )

    def _save_snapshots(self):
        """Persist the totals seen this sync, after the entries they explain."""
        PlaytimeSnapshot.objects.bulk_create(
            [snapshot for snapshot in self.snapshots.values() if snapshot.pk is None],
        )
        PlaytimeSnapshot.objects.bulk_update(
            [snapshot for snapshot in self.snapshots.values() if snapshot.pk],
            fields=["minutes", "seen_at"],
        )

    def _determine_game_status(self, minutes, last_played):
        """Determine game status from Nintendo playtime and last played date."""
        if not minutes and last_played is None:
            return Status.PLANNING.value

        if last_played is not None:
            cutoff = timezone.now() - timedelta(days=RECENTLY_PLAYED_DAYS)
            if timezone.is_naive(last_played):
                last_played = timezone.make_aware(last_played)
            if last_played >= cutoff:
                return Status.IN_PROGRESS.value

        return Status.PAUSED.value

    def _match_with_igdb(self, name):
        """Match a Nintendo title to IGDB by name."""
        for candidate in _search_names(name):
            results = services.search(
                MediaTypes.GAME.value,
                candidate,
                1,
                source=Sources.IGDB.value,
            ).get("results", [])
            if not results:
                continue

            match = results[0]
            logger.info(
                "Matched Nintendo title %s with IGDB ID %s by name %r",
                name,
                match["media_id"],
                candidate,
            )
            return {
                "media_id": match["media_id"],
                "title": match.get("title", name),
                "image": match["image"],
            }

        return None
