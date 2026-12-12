# FORK: shared movie-tracking domain logic for the REST API's movie watch/
# unwatch endpoints (api.fork_views_tracking.MediaMovieWatchView).
import logging

from django.db.models import Q

from app.models import Item, ItemProviderLink, MediaTypes, Movie, Sources, Status
from app.providers import services, tmdb
from app.services import metadata_resolution

logger = logging.getLogger(__name__)


def _find_tracked_movie_by_external_id(user, media_id, source):
    """Return an existing tracked Movie matching an external ID (e.g. IMDb/TVDB)."""
    ext_id = str(media_id).strip()
    if not ext_id:
        return None
    linked_items = ItemProviderLink.objects.filter(
        provider=source,
        provider_media_id=ext_id,
        provider_media_type=MediaTypes.MOVIE.value,
        item__media_type=MediaTypes.MOVIE.value,
        item__movie__user=user,
    ).values("item_id")
    query = Q(item_id__in=linked_items)
    if source == Sources.IMDB.value:
        query |= Q(item__provider_external_ids__imdb_id=ext_id)
    elif source == Sources.TVDB.value:
        query |= Q(item__provider_external_ids__tvdb_id=ext_id)
    return (
        Movie.objects.filter(query, user=user, item__media_type=MediaTypes.MOVIE.value)
        .select_related("item")
        .order_by("id")
        .first()
    )


def _resolve_tmdb_movie_id(media_id, source):
    """Resolve an IMDb or TVDB movie identifier to a TMDB movie ID via TMDB find."""
    ext_source = {
        Sources.IMDB.value: "imdb_id",
        Sources.TVDB.value: "tvdb_id",
    }.get(source)
    if not ext_source:
        return None
    response = tmdb.find(str(media_id), ext_source) or {}
    results = response.get("movie_results") or []
    if results and results[0].get("id") is not None:
        return str(results[0]["id"])
    return None


def resolve_or_create_movie(user, media_id, source):
    """Return the user's tracked Movie row, creating it if it doesn't exist.

    Mirrors resolve_or_create_season's auto-create behavior: a missing
    movie is created In Progress with metadata-derived title/image.
    """
    original_source, original_media_id = source, str(media_id)
    movie = Movie.objects.filter(
        item__media_id=media_id,
        item__source=source,
        item__media_type=MediaTypes.MOVIE.value,
        user=user,
    ).first()
    if movie is not None:
        return movie

    if source in {Sources.IMDB.value, Sources.TVDB.value}:
        linked_movie = _find_tracked_movie_by_external_id(user, media_id, source)
        if linked_movie is not None:
            return linked_movie
        resolved_tmdb_id = _resolve_tmdb_movie_id(media_id, source)
        if not resolved_tmdb_id:
            services.raise_not_found_error(
                source,
                media_id,
                media_type=MediaTypes.MOVIE.value,
            )
        media_id = resolved_tmdb_id
        source = Sources.TMDB.value
        movie = Movie.objects.filter(
            item__media_id=media_id,
            item__source=source,
            item__media_type=MediaTypes.MOVIE.value,
            user=user,
        ).select_related("item").first()
        if movie is not None:
            ext_key = "imdb_id" if original_source == Sources.IMDB.value else "tvdb_id"
            metadata_resolution.upsert_provider_links(
                movie.item,
                {
                    "provider_external_ids": {
                        "tmdb_id": str(media_id),
                        ext_key: original_media_id,
                    },
                },
                provider=source,
                provider_media_type=MediaTypes.MOVIE.value,
            )
            return movie

    metadata = services.get_media_metadata(MediaTypes.MOVIE.value, media_id, source)

    item, _ = Item.objects.get_or_create(
        media_id=media_id,
        source=source,
        media_type=MediaTypes.MOVIE.value,
        defaults={
            "image": metadata.get("image") or "",
            **Item.title_fields_from_metadata(metadata),
        },
    )
    if original_source in {Sources.IMDB.value, Sources.TVDB.value}:
        ext_key = "imdb_id" if original_source == Sources.IMDB.value else "tvdb_id"
        metadata_resolution.upsert_provider_links(
            item,
            {
                **metadata,
                "provider_external_ids": {
                    **(metadata.get("provider_external_ids") or {}),
                    "tmdb_id": str(media_id),
                    ext_key: original_media_id,
                },
            },
            provider=source,
            provider_media_type=MediaTypes.MOVIE.value,
        )

    movie = Movie.objects.create(
        item=item,
        user=user,
        score=None,
        status=Status.IN_PROGRESS.value,
        notes="",
    )
    logger.info("%s did not exist, it was created successfully.", movie)
    return movie
