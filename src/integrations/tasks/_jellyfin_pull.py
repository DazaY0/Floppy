"""Celery tasks for automatic Jellyfin watch-history import.

No manual TSV export/upload required. Two tiers, tried in order for each run:

1. Playback Reporting plugin REST API (``submit_custom_query``) -- full
   per-play history with stable rowids, but only reachable with an admin
   API key and the plugin installed.
2. Core Jellyfin API UserData backfill -- one watch event per played item,
   works with any connected account, used as the fallback when tier 1
   isn't reachable.
"""

import logging

from celery import shared_task
from celery.exceptions import SoftTimeLimitExceeded
from django.contrib.auth import get_user_model
from django.utils import timezone

import events
from app import backfill_queue, cache_utils, statistics_sync
from app.mixins import disable_fetch_releases
from app.providers import credentials
from app.services.watch_state import importing_watch_state
from integrations.imports.helpers import MediaImportError, decrypt_or_raise
from integrations.imports.jellyfin_playback_reporting import (
    JellyfinPlaybackReportingImporter,
)
from integrations.jellyfin_client import (
    JellyfinAuthError,
    JellyfinClient,
    JellyfinClientError,
)
from integrations.tasks import _jellyfin_health

logger = logging.getLogger(__name__)

JELLYFIN_PULL_TASK_NAME = "Pull Jellyfin watch history"
JELLYFIN_PULL_INTERVAL_MINUTES = 240
JELLYFIN_PULL_CONTINUATION_DELAY_SECONDS = 5
PLAYBACK_ACTIVITY_PAGE_SIZE = 2000
# Safety cap on pages fetched per run; when more rows remain, a follow-up task
# is queued right away instead of waiting for the next 4-hour schedule tick.
PLAYBACK_ACTIVITY_MAX_PAGES = 25

ACCOUNT_UPDATE_FIELDS = [
    "playback_reporting_available",
    "playback_reporting_last_rowid",
    "library_backfill_completed_at",
    "last_pull_at",
    "last_pull_error_message",
    "connection_broken",
]


def _has_prior_history(account) -> bool:
    """Return True when an earlier manual Playback Reporting TSV import exists.

    A manual Playback Reporting TSV upload already imported the full history
    under content-hash identities, so the first API pull starts from the
    current max rowid and only picks up new plays. A degraded library backfill
    does not carry full per-play history (and ``play_dedupe`` prevents
    duplicating plays it already recorded), so it must not permanently lock out
    Playback Reporting history once the plugin API becomes reachable.
    """
    from integrations.models import ImportRun

    # Per user, not per server: a second server that sees any earlier import
    # starts from its current max rowid, which can only skip, never repeat.
    return ImportRun.objects.filter(
        user_id=account.user_id,
        source="jellyfin_playback_reporting",
        status=ImportRun.Status.COMPLETED,
    ).exists()


def _run_playback_activity_pull(user, account, client) -> dict | None:
    """Try the Playback Reporting API tier; return None if it's unavailable."""
    # Reprobe whenever it isn't confirmed available, not just on the very
    # first run: a prior "unavailable" result can be a transient outage, a
    # plugin installed after the fact, or a key that later gained admin
    # access. The probe is a single cheap GET, so retrying it every run
    # this tier is skipped is worth the self-healing.
    available = account.playback_reporting_available
    if not available:
        available = client.probe_playback_reporting()
    if not available:
        return None

    since_rowid = account.playback_reporting_last_rowid
    if since_rowid is None:
        try:
            since_rowid = (
                client.fetch_max_playback_activity_rowid()
                if _has_prior_history(account)
                else 0
            )
        except JellyfinAuthError:
            raise
        except JellyfinClientError as exc:
            logger.warning(
                "Jellyfin Playback Reporting fetch failed for user %s, "
                "falling back to library backfill: %s",
                user.id,
                exc,
            )
            return None

    importer = JellyfinPlaybackReportingImporter(user, account)
    library = None
    max_rowid = account.playback_reporting_last_rowid
    has_more = False

    for page_index in range(PLAYBACK_ACTIVITY_MAX_PAGES):
        try:
            page = client.fetch_playback_activity(
                since_rowid, PLAYBACK_ACTIVITY_PAGE_SIZE
            )
        except JellyfinAuthError:
            raise
        except JellyfinClientError as exc:
            # The probe endpoint can succeed while the actual query endpoint
            # still fails (e.g. a broken/incompatible Playback Reporting plugin
            # on the user's server) -- treat a first-page failure the same as
            # "unavailable" and fall back to the library backfill tier.
            if page_index == 0:
                logger.warning(
                    "Jellyfin Playback Reporting fetch failed for user %s, "
                    "falling back to library backfill: %s",
                    user.id,
                    exc,
                )
                return None
            raise

        if not page:
            if (
                page_index == 0
                and library is None
                and account.library_backfill_completed_at is None
            ):
                library = importer._load_library(client)
            break

        if library is None:
            library = importer._load_library(client)

        _, _, page_max_rowid = importer.import_activity_rows(page, library=library)
        if page_max_rowid is None:
            break

        since_rowid = page_max_rowid
        max_rowid = (
            page_max_rowid if max_rowid is None else max(max_rowid, page_max_rowid)
        )
        # Checkpoint after each completed page so a timeout or worker restart
        # never loses progress across a large multi-year history.
        account.playback_reporting_available = True
        account.playback_reporting_last_rowid = max_rowid
        account.save(
            update_fields=[
                "playback_reporting_available",
                "playback_reporting_last_rowid",
            ],
        )

        if len(page) < PLAYBACK_ACTIVITY_PAGE_SIZE:
            break
        if page_index == PLAYBACK_ACTIVITY_MAX_PAGES - 1:
            has_more = True

    account.playback_reporting_available = True
    if max_rowid is not None:
        account.playback_reporting_last_rowid = max_rowid
    elif account.playback_reporting_last_rowid is None:
        # No rows were returned on the very first pull; record the starting
        # cursor (0, or max_rowid after a manual TSV import) so future runs
        # poll for new rows instead of repeating the initial lookup.
        account.playback_reporting_last_rowid = since_rowid

    # One-time gap-fill from Jellyfin's current Played state after Playback
    # Reporting catches up: recovers items marked watched manually, split
    # across <80% sessions, watched before the plugin was installed, or
    # upgraded to a new Jellyfin ItemId.
    if not has_more and account.library_backfill_completed_at is None:
        if library is None:
            library = importer._load_library(client)
        importer.import_library_backfill(library=library, only_unwatched=True)
        account.library_backfill_completed_at = timezone.now()

    return {
        "tier": "playback_reporting",
        "counts": importer.counts,
        "warnings": importer.formatted_warnings(),
        "has_more": has_more,
    }


def _run_library_backfill(user, account) -> dict:
    """Fall back to the core-API UserData backfill tier."""
    importer = JellyfinPlaybackReportingImporter(user, account)
    counts, warnings = importer.import_library_backfill()
    account.playback_reporting_available = False
    account.library_backfill_completed_at = timezone.now()
    return {
        "tier": "library_backfill",
        "counts": counts,
        "warnings": warnings,
        "has_more": False,
    }


def _format_pull_message(result: dict) -> str:
    counts = result["counts"]
    imported = sum(counts.values())
    tier_label = (
        "Playback Reporting history"
        if result["tier"] == "playback_reporting"
        else "current watched state"
    )
    message = (
        f"Jellyfin auto-import ({tier_label}): imported {imported} new play(s)."
        if imported
        else f"Jellyfin auto-import ({tier_label}): nothing new to import."
    )
    if result.get("has_more"):
        message = f"{message} Continuing remaining history in background."
    if result["warnings"]:
        message = f"{message}\n{result['warnings']}"
    return message


@shared_task(bind=True, name=JELLYFIN_PULL_TASK_NAME)
def pull_jellyfin_history(self, user_id, account_id=None):
    """Pull one Jellyfin connection's watch history -- no manual export needed."""
    user = get_user_model().objects.get(id=user_id)
    account, queued = _jellyfin_health.pick_account(
        pull_jellyfin_history,
        user,
        account_id,
    )
    if queued:
        return queued
    if not _jellyfin_health.has_credentials(account):
        msg = "Connect Jellyfin before importing history."
        raise MediaImportError(msg)

    timed_out = False
    result = None
    try:
        api_key = decrypt_or_raise(account.api_key)
        client = JellyfinClient(
            account.base_url,
            api_key,
            account.jellyfin_user_id or None,
        )
        if not _jellyfin_health.reprobe_if_broken(
            account,
            error_field="last_pull_error_message",
            client=client,
        ):
            return "Skipped: Jellyfin rejected the API key. Reconnect Jellyfin."

        # A large initial backfill can complete thousands of movies/episodes
        # in one run; match import_media()'s context guards so per-item
        # calendar/statistics/watch-state side effects are coalesced and
        # personal metadata keys are visible.
        with (
            disable_fetch_releases(),
            backfill_queue.defer_backfill_publication(),
            statistics_sync.coalesce_import_changes(user.id) as statistics_changes,
            credentials.current_user_scope(user),
            importing_watch_state(),
        ):
            try:
                result = _run_playback_activity_pull(user, account, client)
                if result is None:
                    account.playback_reporting_available = False
                    result = _run_library_backfill(user, account)
            except SoftTimeLimitExceeded:
                timed_out = True
                logger.info(
                    "Jellyfin history pull hit soft time limit for user %s account %s; "
                    "checkpointing and scheduling continuation",
                    user.id,
                    account.id,
                )
            else:
                statistics_changes["unchanged"] = not sum(result["counts"].values())
    except (JellyfinClientError, MediaImportError) as exc:
        logger.warning(
            "Jellyfin history pull failed for user %s account %s: %s",
            user_id,
            account_id,
            exc,
        )
        _jellyfin_health.handle_failure(
            self,
            account,
            exc,
            error_field="last_pull_error_message",
        )
        raise

    account.last_pull_at = timezone.now()
    account.last_pull_error_message = ""
    account.connection_broken = False
    account.save(update_fields=ACCOUNT_UPDATE_FIELDS)

    if timed_out:
        cache_utils.clear_library_view_caches(user.id, media_types=("tv",))
        events.tasks.reload_calendar.delay()
        pull_jellyfin_history.apply_async(
            kwargs={"user_id": user.id, "account_id": account.id},
            countdown=JELLYFIN_PULL_CONTINUATION_DELAY_SECONDS,
        )
        return (
            "Jellyfin auto-import paused at task time limit; "
            "continuing remaining history in background."
        )

    if sum(result["counts"].values()):
        cache_utils.clear_library_view_caches(user.id, media_types=("tv",))
        events.tasks.reload_calendar.delay()

    if result.get("has_more"):
        pull_jellyfin_history.apply_async(
            kwargs={"user_id": user.id, "account_id": account.id},
            countdown=JELLYFIN_PULL_CONTINUATION_DELAY_SECONDS,
        )

    return _format_pull_message(result)
