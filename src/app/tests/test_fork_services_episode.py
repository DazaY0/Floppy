from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase

from app import fork_services_episode
from app.models import MediaTypes, Sources


class ResolveOrCreateSeasonMalformedMetadataTests(TestCase):
    """Regression test for #957: malformed provider metadata must not leak
    a raw AttributeError ("'list' object has no attribute 'get'").
    """

    def setUp(self):
        self.user = get_user_model().objects.create_user(username="owner")

    def test_list_season_payload_does_not_raise(self):
        with patch(
            "app.fork_services_episode.services.get_media_metadata",
            return_value={
                "season/1": ["not", "a", "dict"],
                "title": "Show",
                "image": "/show.jpg",
            },
        ):
            season = fork_services_episode.resolve_or_create_season(
                self.user,
                media_id="show",
                source=Sources.TMDB.value,
                season_number=1,
            )

        self.assertIsNotNone(season)
        self.assertEqual(season.item.media_type, MediaTypes.SEASON.value)
        self.assertEqual(season.item.title, "Show")
        self.assertEqual(season.item.image, "/show.jpg")

    def test_missing_season_key_does_not_raise(self):
        with patch(
            "app.fork_services_episode.services.get_media_metadata",
            return_value={"title": "Show", "image": "/show.jpg"},
        ):
            season = fork_services_episode.resolve_or_create_season(
                self.user,
                media_id="show",
                source=Sources.TMDB.value,
                season_number=1,
            )

        self.assertIsNotNone(season)
        self.assertEqual(season.item.title, "Show")
        self.assertEqual(season.item.image, "/show.jpg")


class ResolveOrCreateExternalIdFallbackTests(TestCase):
    """IMDb/unconfigured-TVDB lookups resolve via TMDB and persist links."""

    def setUp(self):
        self.user = get_user_model().objects.create_user(username="fallback-owner")

    @patch("app.fork_services_episode.tvdb.enabled", return_value=False)
    @patch(
        "app.fork_services_episode.tmdb.find",
        return_value={"tv_results": [{"id": 1668}]},
    )
    @patch(
        "app.fork_services_episode.services.get_media_metadata",
        return_value={"title": "Friends", "image": "/friends.jpg", "season/1": {}},
    )
    def test_tvdb_show_resolves_to_tmdb_and_caches_provider_link(
        self,
        _mock_metadata,
        mock_find,
        _mock_tvdb_enabled,
    ):
        from app.models import ItemProviderLink

        season = fork_services_episode.resolve_or_create_season(
            self.user,
            media_id="79168",
            source=Sources.TVDB.value,
            season_number=1,
        )

        self.assertEqual(season.item.source, Sources.TMDB.value)
        self.assertEqual(season.item.media_id, "1668")
        self.assertTrue(
            ItemProviderLink.objects.filter(
                item=season.related_tv.item,
                provider=Sources.TVDB.value,
                provider_media_id="79168",
                provider_media_type=MediaTypes.TV.value,
            ).exists()
        )
        self.assertEqual(mock_find.call_count, 1)

        # A second episode lookup hits the persisted link instead of calling tmdb.find again.
        season_again = fork_services_episode.resolve_or_create_season(
            self.user,
            media_id="79168",
            source=Sources.TVDB.value,
            season_number=1,
        )
        self.assertEqual(season_again.pk, season.pk)
        self.assertEqual(mock_find.call_count, 1)

    @patch(
        "app.fork_services_movie.tmdb.find",
        return_value={"movie_results": [{"id": 603}]},
    )
    @patch(
        "app.fork_services_movie.services.get_media_metadata",
        return_value={"title": "The Matrix", "image": "/matrix.jpg", "max_progress": 1},
    )
    def test_imdb_movie_resolves_to_tmdb_and_caches_provider_link(
        self,
        _mock_metadata,
        mock_find,
    ):
        from app import fork_services_movie

        movie = fork_services_movie.resolve_or_create_movie(
            self.user,
            media_id="tt0133093",
            source=Sources.IMDB.value,
        )
        movie.item.refresh_from_db()

        self.assertEqual(movie.item.source, Sources.TMDB.value)
        self.assertEqual(movie.item.media_id, "603")
        self.assertEqual(movie.item.provider_external_ids.get("imdb_id"), "tt0133093")
        self.assertEqual(mock_find.call_count, 1)

        movie_again = fork_services_movie.resolve_or_create_movie(
            self.user,
            media_id="tt0133093",
            source=Sources.IMDB.value,
        )
        self.assertEqual(movie_again.pk, movie.pk)
        self.assertEqual(mock_find.call_count, 1)
