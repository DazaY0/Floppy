import logging
from collections import defaultdict
from datetime import UTC
from decimal import Decimal

import requests
from django.apps import apps
from django.urls import reverse
from django.utils import timezone

import app
from app import helpers as app_helpers
from app.models import MediaTypes, Sources, Status
from app.providers import credentials, services
from integrations import external_references, import_progress
from integrations.imports import helpers
from integrations.imports.helpers import MediaImportError, MediaImportUnexpectedError
from integrations.models import ExternalReferenceReviewStatus

logger = logging.getLogger(__name__)

ANILIST_UPDATE_FIELDS = (
    "status",
    "progress",
    "progressed_at",
    "score",
    "scored_at",
    "start_date",
    "end_date",
    "notes",
)


def _normalize_score(value):
    if value is None:
        return None
    return Decimal(str(value)).quantize(Decimal("0.1"))


def _calendar_date(value):
    if value is None:
        return None
    if timezone.is_aware(value):
        return timezone.localtime(value).date()
    return value.date()


def get_token(request, redirect_uri=None):
    """View for getting the AniList OAuth2 token."""
    code = request.GET["code"]

    url = "https://anilist.co/api/v2/oauth/token"

    params = {
        "client_id": credentials.get("anilist", "client_id"),
        "client_secret": credentials.get("anilist", "client_secret"),
        "code": code,
        "grant_type": "authorization_code",
        "redirect_uri": redirect_uri
        or app_helpers.build_absolute_app_url(
            request,
            reverse("import_anilist_private"),
        ),
    }

    try:
        token_response = app.providers.services.api_request(
            "ANILIST",
            "POST",
            url,
            params=params,
        )
    except services.ProviderAPIError as error:
        if error.status_code == requests.codes.unauthorized:
            msg = "Invalid Anilist secret key."
            raise MediaImportError(msg) from error
        raise

    return {
        "access_token": token_response["access_token"],
        "username": get_username_from_oauth(token_response["access_token"]),
    }


def get_username_from_oauth(access_token):
    """Get AniList username from access token."""
    query = """
    query {
        Viewer {
            name
        }
    }
    """

    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json",
    }

    try:
        response = app.providers.services.api_request(
            "ANILIST",
            "POST",
            "https://graphql.anilist.co",
            headers=headers,
            params={"query": query},
        )
    except services.ProviderAPIError as error:
        if error.status_code == requests.codes.unauthorized:
            msg = "Invalid AniList access token."
            raise MediaImportError(msg) from error
        raise

    return response["data"]["Viewer"]["name"]


def importer(token, user, mode, username):
    """Import anime and manga ratings from Anilist."""
    anilist_importer = AniListImporter(token, user, mode, username)
    return anilist_importer.import_data()


class AniListImporter:
    """Class to handle importing user data from AniList."""

    def __init__(self, token, user, mode, username):
        """Initialize the importer with username, user, and mode.

        Args:
            username (str): AniList username to import from
            token (str): Encrypted access token for private imports (optional)
            user: Django user object to import data for
            mode (str): Import mode ("new" or "overwrite")
        """
        self.username = username
        self.token = token
        self.user = user
        self.mode = mode
        self.warnings = []

        if self.token is not None:
            self.token = helpers.decrypt_or_raise(self.token)

        # Track existing anime/manga rows per (media_type, source, media_id) in
        # chronological order so overwrite mode can update in place without
        # ever deleting historical or Floppy-only reread entries.
        self.existing_rows = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
        for media_type in (MediaTypes.ANIME.value, MediaTypes.MANGA.value):
            model = apps.get_model(app_label="app", model_name=media_type)
            for row in (
                model.objects.filter(user=user)
                .select_related("item")
                .order_by("created_at", "id")
            ):
                self.existing_rows[media_type][row.item.source][row.item.media_id].append(
                    row,
                )
        self.deleted_media = helpers.get_deleted_media(user)
        self._processed_keys = set()

        # Track bulk creation and in-place update lists for each media type
        self.bulk_media = defaultdict(list)
        self.bulk_updates = defaultdict(list)
        self._queued_update_pks = set()

        logger.info(
            "Initialized AniList importer for user %s with mode %s",
            username,
            mode,
        )

    def import_data(self):
        """Import all user data from AniList."""
        query = """
        query ($userName: String){
            anime: MediaListCollection(userName: $userName, type: ANIME) {
                lists {
                    isCustomList
                    entries {
                        media{
                            id
                            title {
                                userPreferred
                            }
                            coverImage {
                                large
                            }
                            idMal
                            chapters
                            episodes
                        }
                        status
                        score(format: POINT_10_DECIMAL)
                        progress
                        startedAt {
                            year
                            month
                            day
                        }
                        completedAt {
                            year
                            month
                            day
                        }
                        updatedAt
                        repeat
                        notes
                    }
                }
            }
            manga: MediaListCollection(userName: $userName, type: MANGA) {
                lists {
                    isCustomList
                    entries {
                        media{
                            id
                            title {
                                userPreferred
                            }
                            coverImage {
                                large
                            }
                            idMal
                            chapters
                        }
                        status
                        score(format: POINT_10_DECIMAL)
                        progress
                        startedAt {
                            year
                            month
                            day
                        }
                        completedAt {
                            year
                            month
                            day
                        }
                        updatedAt
                        repeat
                        notes
                    }
                }
            }
        }
        """
        variables = {"userName": self.username}
        url = "https://graphql.anilist.co"

        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"

        logger.info("Fetching anime and manga from AniList account")

        try:
            response = app.providers.services.api_request(
                "ANILIST",
                "POST",
                url,
                params={"query": query, "variables": variables},
                headers=headers,
            )
        except requests.exceptions.HTTPError as error:
            error_message = error.response.json()["errors"][0].get("message")
            if error_message == "User not found":
                msg = f"User {self.username} not found."
                raise MediaImportError(msg) from error
            if error_message == "Private User":
                msg = f"User {self.username} is private."
                raise MediaImportError(msg) from error
            raise

        self._progress_total = sum(
            len(status_list["entries"])
            for media_data in (response["data"]["anime"], response["data"]["manga"])
            for status_list in media_data["lists"]
            if not status_list["isCustomList"]
        )
        self._progress_current = 0

        self._process_media_data(response["data"]["anime"], MediaTypes.ANIME.value)
        self._process_media_data(response["data"]["manga"], MediaTypes.MANGA.value)

        helpers.bulk_create_media(self.bulk_media, self.user)
        for media_type, rows in self.bulk_updates.items():
            if rows:
                model = apps.get_model(app_label="app", model_name=media_type)
                helpers.bulk_update_media(
                    rows,
                    model,
                    ANILIST_UPDATE_FIELDS,
                    self.user,
                    change_reason="AniList sync",
                )

        imported_counts = {}
        for media_type in (MediaTypes.ANIME.value, MediaTypes.MANGA.value):
            count = len(self.bulk_media.get(media_type, ())) + len(
                self.bulk_updates.get(media_type, ()),
            )
            if count:
                imported_counts[media_type] = count

        deduplicated_messages = "\n".join(dict.fromkeys(self.warnings))
        return imported_counts, deduplicated_messages

    def _process_media_data(self, media_data, media_type):
        """Process media data for a specific type (anime/manga)."""
        logger.info("Processing %s from AniList", media_type)

        for status_list in media_data["lists"]:
            if not status_list["isCustomList"]:
                for content in status_list["entries"]:
                    self._progress_current += 1
                    import_progress.report(
                        self._progress_current,
                        self._progress_total,
                        "AniList",
                    )
                    try:
                        self._process_entry(content, media_type)
                    except Exception as e:
                        msg = f"Error processing history entry: {content}"
                        raise MediaImportUnexpectedError(msg) from e

    def _process_entry(self, content, media_type):
        """Process a single entry from AniList."""
        media = content["media"]
        anilist_id = media.get("id")
        title = media["title"]["userPreferred"]
        reference = (
            external_references.lookup_anilist_reference(
                self.user,
                self.username,
                anilist_id,
                media_type,
            )
            if anilist_id is not None
            else None
        )
        decision = external_references.saved_decision(reference)
        if decision and decision["ignored"]:
            return

        target_item = decision["target"] if decision else None
        if target_item is not None:
            source = target_item.source
            media_id = target_item.media_id
        else:
            if media["idMal"] is None:
                if anilist_id is not None:
                    external_references.save_observation(
                        self.user,
                        "anilist",
                        external_references.anilist_source_account(self.username),
                        "anilist_media_id",
                        anilist_id,
                        media_type,
                        matched_item=None,
                        metadata={"title": title},
                        needs_review=True,
                    )
                self.warnings.append(f"{title}: No matching MAL ID.")
                return
            if (
                reference is not None
                and reference.review_status
                == ExternalReferenceReviewStatus.NEEDS_REVIEW.value
            ):
                reference.delete()
            source = Sources.MAL.value
            media_id = str(media["idMal"])

        # Respect user deletions and skip duplicates within the same response.
        if media_id in self.deleted_media[media_type][source]:
            return
        entry_key = (media_type, source, media_id)
        if entry_key in self._processed_keys:
            return
        self._processed_keys.add(entry_key)

        existing = self.existing_rows[media_type][source].get(media_id, [])
        if existing and self.mode != "overwrite":
            return

        if content["status"] in ("CURRENT", "REPEATING"):
            status = Status.IN_PROGRESS.value
        else:
            status = content["status"].capitalize()

        model = apps.get_model(app_label="app", model_name=media_type)
        updated_at = (
            timezone.now()
            if content["updatedAt"] == 0
            else timezone.datetime.fromtimestamp(content["updatedAt"], tz=UTC)
        )

        repeats_count = content["repeat"] or 0
        # AniList uses zero for an unrated entry; Floppy permits a real zero.
        score = content["score"] or None
        if content["status"] == "REPEATING" and repeats_count == 0:
            repeats_count = 1
        progress = content["progress"] or 0
        max_progress = (
            content["media"].get("episodes") or content["media"].get("chapters") or 0
        )
        start_date = self._get_date(content["startedAt"])
        end_date = self._get_date(content["completedAt"])
        notes = content["notes"] or ""

        if existing:
            item = existing[0].item
            self._sync_existing_entries(
                existing,
                model=model,
                item=item,
                media_type=media_type,
                status=status,
                progress=progress,
                max_progress=max_progress,
                score=score,
                start_date=start_date,
                end_date=end_date,
                notes=notes,
                repeats_count=repeats_count,
                updated_at=updated_at,
            )
            return

        if target_item is not None:
            item = target_item
        else:
            item, _ = helpers.get_or_create_item_across_buckets(
                user=self.user,
                media_id=media_id,
                source=source,
                media_type=media_type,
                defaults={
                    **app.models.Item.title_fields_from_metadata(
                        {
                            "title": title,
                            "localized_title": title,
                            "original_title": None,
                        },
                    ),
                    "image": media["coverImage"]["large"],
                },
            )

        self._append_repeat_entries(
            model=model,
            item=item,
            media_type=media_type,
            count=repeats_count,
            max_progress=max_progress,
            score=score,
            start_date=start_date,
            notes=notes,
            updated_at=updated_at,
        )
        self._append_entry(
            model=model,
            item=item,
            media_type=media_type,
            status=status,
            progress=progress,
            score=score,
            start_date=start_date,
            end_date=end_date,
            notes=notes,
            updated_at=updated_at,
        )

    def _append_repeat_entries(
        self,
        *,
        model,
        item,
        media_type,
        count,
        max_progress,
        score,
        start_date,
        notes,
        updated_at,
    ):
        for _ in range(count):
            self._append_entry(
                model=model,
                item=item,
                media_type=media_type,
                status=Status.COMPLETED.value,
                progress=max_progress,
                score=score,
                start_date=start_date,
                end_date=None,
                notes=notes,
                updated_at=updated_at,
            )

    def _append_entry(
        self,
        *,
        model,
        item,
        media_type,
        status,
        progress,
        score,
        start_date,
        end_date,
        notes,
        updated_at,
    ):
        instance = model(
            item=item,
            user=self.user,
            score=score,
            progress=progress,
            status=status,
            start_date=start_date,
            end_date=end_date,
            notes=notes,
        )
        instance._history_date = updated_at
        self.bulk_media[media_type].append(instance)

    def _queue_row_update(
        self,
        row,
        *,
        media_type,
        status,
        progress,
        score,
        start_date,
        end_date,
        notes,
        updated_at,
    ):
        """Update only changed fields on an existing row, preserving Floppy-only data."""
        changed = False
        if row.status != status:
            was_completed = row.status == Status.COMPLETED.value
            row.status = status
            changed = True
            if (
                was_completed
                and status != Status.COMPLETED.value
                and end_date is None
                and row.end_date is not None
            ):
                row.end_date = None

        if row.progress != progress:
            row.progress = progress
            row.progressed_at = updated_at
            changed = True

        if score is not None and _normalize_score(row.score) != _normalize_score(score):
            row.score = _normalize_score(score)
            row.scored_at = updated_at
            changed = True

        if start_date is not None and _calendar_date(row.start_date) != _calendar_date(
            start_date,
        ):
            row.start_date = start_date
            changed = True

        if end_date is not None and _calendar_date(row.end_date) != _calendar_date(
            end_date,
        ):
            row.end_date = end_date
            changed = True

        if notes and row.notes != notes:
            row.notes = notes
            changed = True

        if changed and row.pk not in self._queued_update_pks:
            row._history_date = updated_at
            self._queued_update_pks.add(row.pk)
            self.bulk_updates[media_type].append(row)

    def _sync_existing_entries(
        self,
        existing,
        *,
        model,
        item,
        media_type,
        status,
        progress,
        max_progress,
        score,
        start_date,
        end_date,
        notes,
        repeats_count,
        updated_at,
    ):
        """Reconcile AniList state into existing rows without ever deleting rows."""
        completed_rows = [
            row for row in existing if row.status == Status.COMPLETED.value
        ]
        active_rows = [row for row in existing if row.status != Status.COMPLETED.value]

        if status == Status.COMPLETED.value:
            target_completed = repeats_count + 1
            if len(completed_rows) >= target_completed:
                # Floppy already has all of AniList's completed runs; never touch
                # any active Floppy-only reread row.
                self._queue_row_update(
                    completed_rows[-1],
                    media_type=media_type,
                    status=status,
                    progress=progress,
                    score=score,
                    start_date=start_date,
                    end_date=end_date,
                    notes=notes,
                    updated_at=updated_at,
                )
                return

            missing = target_completed - len(completed_rows)
            if active_rows:
                self._queue_row_update(
                    active_rows[-1],
                    media_type=media_type,
                    status=status,
                    progress=progress,
                    score=score,
                    start_date=start_date,
                    end_date=end_date,
                    notes=notes,
                    updated_at=updated_at,
                )
                self._append_repeat_entries(
                    model=model,
                    item=item,
                    media_type=media_type,
                    count=missing - 1,
                    max_progress=max_progress,
                    score=score,
                    start_date=start_date,
                    notes=notes,
                    updated_at=updated_at,
                )
                return

            self._append_repeat_entries(
                model=model,
                item=item,
                media_type=media_type,
                count=missing - 1,
                max_progress=max_progress,
                score=score,
                start_date=start_date,
                notes=notes,
                updated_at=updated_at,
            )
            self._append_entry(
                model=model,
                item=item,
                media_type=media_type,
                status=status,
                progress=progress,
                score=score,
                start_date=start_date,
                end_date=end_date,
                notes=notes,
                updated_at=updated_at,
            )
            return

        missing_repeats = max(0, repeats_count - len(completed_rows))
        self._append_repeat_entries(
            model=model,
            item=item,
            media_type=media_type,
            count=missing_repeats,
            max_progress=max_progress,
            score=score,
            start_date=start_date,
            notes=notes,
            updated_at=updated_at,
        )

        if active_rows:
            self._queue_row_update(
                active_rows[-1],
                media_type=media_type,
                status=status,
                progress=progress,
                score=score,
                start_date=start_date,
                end_date=end_date,
                notes=notes,
                updated_at=updated_at,
            )
        elif repeats_count >= 1:
            # AniList started a reread while all existing Floppy rows are
            # completed: preserve the finished row(s) and append the reread.
            self._append_entry(
                model=model,
                item=item,
                media_type=media_type,
                status=status,
                progress=progress,
                score=score,
                start_date=start_date,
                end_date=end_date,
                notes=notes,
                updated_at=updated_at,
            )
        else:
            self._queue_row_update(
                completed_rows[-1],
                media_type=media_type,
                status=status,
                progress=progress,
                score=score,
                start_date=start_date,
                end_date=end_date,
                notes=notes,
                updated_at=updated_at,
            )

    def _get_date(self, date_dict):
        """Return date object from date dict."""
        if not date_dict["year"]:
            return None

        month = date_dict["month"] or 1
        day = date_dict["day"] or 1

        return timezone.datetime(
            year=date_dict["year"],
            month=month,
            day=day,
            hour=0,
            minute=0,
            second=0,
            tzinfo=timezone.get_current_timezone(),
        )
