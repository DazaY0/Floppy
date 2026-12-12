# FORK: shared episode-tracking domain logic used by both the web views
# (save_views.episode_save / episode_drop) and the REST API, so the two
# surfaces cannot drift apart.
import logging
from dataclasses import dataclass
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q

from app import cache_utils
from app.db_retry import run_retryable_db_operation
from app.models import (
    Episode,
    Item,
    ItemProviderLink,
    MediaTypes,
    Season,
    Sources,
    Status,
)
from app.providers import services, tmdb, tvdb
from app.services import metadata_resolution

logger = logging.getLogger(__name__)
EPISODE_WATCH_CONFLICT_CODE = "EPISODE-WATCH-CONFLICT-001"


class EpisodeWatchConflictError(Exception):
    """A private watch token was already claimed by another identity."""

    code = EPISODE_WATCH_CONFLICT_CODE

    def __init__(self):
        """Expose only the stable public conflict code."""
        super().__init__(self.code)


@dataclass(frozen=True, slots=True)
class EpisodeWatchResult:
    """Persisted Episode plus whether this request created it."""

    episode: Episode
    created: bool


def normalize_watch_operation_id(value):
    """Return a UUID or reject malformed private form state safely."""
    if value in (None, ""):
        return None
    try:
        return UUID(str(value))
    except (AttributeError, TypeError, ValueError) as error:
        message = "Invalid watch operation."
        raise ValidationError(message, code="invalid") from error


def _resolve_claimed_watch(episode, *, user_id, season_id=None, item_id=None):
    same_identity = episode.related_season.user_id == user_id
    if season_id is not None:
        same_identity = same_identity and episode.related_season_id == season_id
    if item_id is not None:
        same_identity = same_identity and episode.item_id == item_id
    if not same_identity:
        raise EpisodeWatchConflictError
    return EpisodeWatchResult(episode=episode, created=False)


def resolve_episode_watch_replay(episode, *, user_id, season_id=None, item_id=None):
    """Resolve a quick-progress retry against its persisted winning watch."""
    return _resolve_claimed_watch(
        episode,
        user_id=user_id,
        season_id=season_id,
        item_id=item_id,
    )


def _find_external_episode(related_season, item, external_id):
    """Return the episode play claimed by a client-supplied external id."""
    return (
        Episode.objects.filter(
            related_season=related_season,
            item=item,
            external_id=external_id,
        )
        .select_related("related_season", "item")
        .first()
    )


def create_episode_watch(
    related_season,
    item,
    end_date,
    *,
    watch_operation_id=None,
    external_id=None,
    **episode_fields,
):
    """Create one Episode watch, replaying a previously claimed private token.

    ``watch_operation_id`` is the private web-form token; ``external_id`` is
    the public client-supplied play id. Either one makes the call safe to
    retry: a replay returns the winning play with ``created=False`` instead of
    appending a second copy.
    """
    operation_id = normalize_watch_operation_id(watch_operation_id)
    if external_id is not None:
        external_id = str(external_id).strip() or None
    identity = {
        "user_id": related_season.user_id,
        "season_id": related_season.id,
        "item_id": item.id,
    }

    def create_or_replay():
        if operation_id is not None:
            claimed = (
                Episode.objects.filter(watch_operation_id=operation_id)
                .select_related("related_season", "item")
                .first()
            )
            if claimed is not None:
                return _resolve_claimed_watch(claimed, **identity)

        if external_id is not None:
            existing = _find_external_episode(related_season, item, external_id)
            if existing is not None:
                return EpisodeWatchResult(episode=existing, created=False)

        try:
            with transaction.atomic():
                episode = Episode.objects.create(
                    related_season=related_season,
                    item=item,
                    end_date=end_date,
                    watch_operation_id=operation_id,
                    external_id=external_id,
                    **episode_fields,
                )
        except IntegrityError as error:
            if operation_id is None and external_id is None:
                raise
            if operation_id is not None:
                claimed = (
                    Episode.objects.filter(watch_operation_id=operation_id)
                    .select_related("related_season", "item")
                    .first()
                )
                if claimed is not None:
                    return _resolve_claimed_watch(claimed, **identity)
            if external_id is not None:
                existing = _find_external_episode(
                    related_season,
                    item,
                    external_id,
                )
                if existing is not None:
                    return EpisodeWatchResult(episode=existing, created=False)
            raise EpisodeWatchConflictError from error
        return EpisodeWatchResult(episode=episode, created=True)

    return run_retryable_db_operation(
        create_or_replay,
        operation_name="episode watch",
        operation_logger=logger,
    ).value


def _resolve_tv_fallback_identity(user, media_id, source):
    """Resolve an IMDb or unconfigured-TVDB series ID to an existing or TMDB show."""
    ext_id = str(media_id).strip()
    if not ext_id:
        return media_id, source

    linked_tv_ids = ItemProviderLink.objects.filter(
        provider=source,
        provider_media_id=ext_id,
        provider_media_type=MediaTypes.TV.value,
        item__media_type=MediaTypes.TV.value,
        item__tv__user=user,
    ).values("item_id")
    direct_query = Q(id__in=linked_tv_ids)
    if source == Sources.IMDB.value:
        direct_query |= Q(provider_external_ids__imdb_id=ext_id)
    elif source == Sources.TVDB.value:
        direct_query |= Q(provider_external_ids__tvdb_id=ext_id)
    tracked_tv_item = (
        Item.objects.filter(
            direct_query,
            media_type=MediaTypes.TV.value,
            tv__user=user,
        )
        .order_by("id")
        .first()
    )
    if tracked_tv_item is not None:
        return str(tracked_tv_item.media_id), tracked_tv_item.source

    ext_source = {
        Sources.IMDB.value: "imdb_id",
        Sources.TVDB.value: "tvdb_id",
    }.get(source)
    if ext_source:
        response = tmdb.find(ext_id, ext_source) or {}
        tv_results = response.get("tv_results") or []
        if tv_results and tv_results[0].get("id") is not None:
            return str(tv_results[0]["id"]), Sources.TMDB.value

    if source == Sources.IMDB.value:
        services.raise_not_found_error(
            source,
            media_id,
            media_type=MediaTypes.TV.value,
        )
    return media_id, source


def resolve_or_create_season(
    user,
    media_id,
    source,
    season_number,
    library_media_type="",
    *,
    prepare_only=False,
    status=Status.IN_PROGRESS.value,
):
    """Return the user's tracked Season row, creating it if it doesn't exist.

    Mirrors the season auto-create behavior of the web episode actions:
    missing seasons are created In Progress (or ``status``) with
    metadata-derived title/image.
    """
    original_source, original_media_id = source, str(media_id)
    related_season = metadata_resolution.find_tracked_season(
        user,
        media_id,
        source,
        season_number,
        library_media_type=library_media_type or None,
    )
    if related_season is None and (
        source == Sources.IMDB.value
        or (source == Sources.TVDB.value and not tvdb.enabled(user))
    ):
        resolved_id, resolved_source = _resolve_tv_fallback_identity(
            user,
            media_id,
            source,
        )
        if (resolved_id, resolved_source) != (media_id, source):
            media_id, source = resolved_id, resolved_source
            related_season = metadata_resolution.find_tracked_season(
                user,
                media_id,
                source,
                season_number,
                library_media_type=library_media_type or None,
            )
            if (
                related_season is not None
                and original_source in {Sources.IMDB.value, Sources.TVDB.value}
                and source == Sources.TMDB.value
                and related_season.related_tv is not None
            ):
                ext_key = (
                    "imdb_id"
                    if original_source == Sources.IMDB.value
                    else "tvdb_id"
                )
                metadata_resolution.upsert_provider_links(
                    related_season.related_tv.item,
                    {
                        "provider_external_ids": {
                            "tmdb_id": str(media_id),
                            ext_key: original_media_id,
                        },
                    },
                    provider=source,
                    provider_media_type=MediaTypes.TV.value,
                )
    if related_season is None:
        tv_with_seasons_metadata = services.get_media_metadata(
            "tv_with_seasons",
            media_id,
            source,
            [season_number],
        )
        season_metadata = tv_with_seasons_metadata.get(f"season/{season_number}")
        if not isinstance(season_metadata, dict):
            season_metadata = {}

        # Use season poster if available, otherwise fallback to TV show poster
        season_image = season_metadata.get("image") or tv_with_seasons_metadata.get(
            "image",
        )

        item = metadata_resolution.get_or_create_tracked_season_item(
            media_id,
            source,
            season_number,
            provider=source,
            library_media_type=library_media_type or MediaTypes.SEASON.value,
            metadata=None,
            defaults={
                **Item.title_fields_from_metadata(tv_with_seasons_metadata),
                "image": season_image,
            },
        )
        related_season = Season(
            item=item,
            user=user,
            score=None,
            status=status,
            notes="",
        )
        if prepare_only:
            # Ordered destinations belong to an already tracked show. Resolve
            # its identity without committing a tracking parent before sealing.
            related_season.related_tv = related_season.get_tv()
        else:
            related_season.save()
            if (
                original_source in {Sources.IMDB.value, Sources.TVDB.value}
                and source == Sources.TMDB.value
                and related_season.related_tv is not None
            ):
                ext_key = (
                    "imdb_id"
                    if original_source == Sources.IMDB.value
                    else "tvdb_id"
                )
                metadata_resolution.upsert_provider_links(
                    related_season.related_tv.item,
                    {
                        **tv_with_seasons_metadata,
                        "provider_external_ids": {
                            **(
                                tv_with_seasons_metadata.get("provider_external_ids")
                                or {}
                            ),
                            "tmdb_id": str(media_id),
                            ext_key: original_media_id,
                        },
                    },
                    provider=source,
                    provider_media_type=MediaTypes.TV.value,
                )

        if not prepare_only:
            logger.info("%s did not exist, it was created successfully.", related_season)

    _sync_library_media_type(related_season, library_media_type)
    return related_season


def _sync_library_media_type(related_season, library_media_type):
    """Propagate an explicit library bucket to the season and TV items."""
    if not library_media_type:
        return
    if related_season.item.library_media_type != library_media_type:
        related_season.item.library_media_type = library_media_type
        related_season.item.save(update_fields=["library_media_type"])
    if (
        related_season.related_tv
        and related_season.related_tv.item.library_media_type != library_media_type
    ):
        related_season.related_tv.item.library_media_type = library_media_type
        related_season.related_tv.item.save(update_fields=["library_media_type"])


def drop_episode(related_season, episode_number):
    """Mark an episode dropped — advances progress without watch history."""
    item = related_season.get_episode_item(episode_number)
    episode_record = Episode.objects.create(
        related_season=related_season,
        item=item,
        end_date=None,
        dropped=True,
        status=Status.DROPPED.value,
    )
    logger.info("%s dropped successfully.", episode_record)
    cache_utils.clear_library_view_caches(
        related_season.user_id,
        media_types=(MediaTypes.EPISODE.value,),
    )
    return episode_record
