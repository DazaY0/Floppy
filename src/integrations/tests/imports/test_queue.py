import csv
import io
from datetime import UTC, datetime
from decimal import Decimal
from http import HTTPStatus as HTTP  # noqa: N814
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from app.models import TV, Item, MediaTypes, Movie, Sources, Status
from app.providers import tmdb
from config import celery_app
from integrations import tasks
from integrations.imports import helpers
from integrations.imports.helpers import MediaImportError
from integrations.imports.queue import importer
from integrations.upload_staging import discard_staged_upload


def _build_queue_csv(*rows, headers=("action", "title", "m_updated_at", "comment")):
    """Build a UTF-8 CSV byte payload in Queue's export shape."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, quoting=csv.QUOTE_ALL)
    writer.writerow(headers)
    for row in rows:
        writer.writerow(row)
    return buffer.getvalue().encode("utf-8")


def _search_result(
    media_id,
    media_type,
    title,
    *,
    original_title=None,
    localized_title=None,
    vote_count=100,
    popularity=10.0,
    year=2020,
):
    return {
        "media_id": media_id,
        "source": Sources.TMDB.value,
        "media_type": media_type,
        "title": title,
        "original_title": original_title or title,
        "localized_title": localized_title or title,
        "image": "poster.jpg",
        "year": year,
        "origin_country": [],
        "popularity": popularity,
        "vote_count": vote_count,
    }


class TmdbSearchMultiTests(TestCase):
    """Test TMDB multi-search wrapper used by Queue title resolution."""

    def setUp(self):
        cache.clear()

    @override_settings(TMDB_NSFW=True)
    @patch("app.providers.tmdb.services.api_request")
    def test_search_multi_filters_people_caches_and_preserves_popularity(
        self,
        mock_api_request,
    ):
        mock_api_request.return_value = {
            "total_results": 3,
            "results": [
                {
                    "id": 999,
                    "media_type": "person",
                    "name": "Brad Pitt",
                    "popularity": 99.0,
                },
                {
                    "id": 550,
                    "media_type": "movie",
                    "title": "Fight Club",
                    "original_title": "Fight Club",
                    "release_date": "1999-10-15",
                    "poster_path": "/fight.jpg",
                    "popularity": 61.4,
                    "vote_count": 27000,
                },
                {
                    "id": 76479,
                    "media_type": "tv",
                    "name": "The Boys",
                    "original_name": "The Boys",
                    "first_air_date": "2019-07-25",
                    "poster_path": None,
                    "origin_country": ["US"],
                    "popularity": 180.5,
                    "vote_count": 10000,
                },
            ],
        }

        first = tmdb.search_multi("Fight Club", page=1, language="en-US")
        second = tmdb.search_multi("Fight Club", page=1, language="en-US")

        self.assertEqual(mock_api_request.call_count, 1)
        params = mock_api_request.call_args.kwargs["params"]
        self.assertEqual(params["language"], "en-US")
        self.assertEqual(params["include_adult"], "true")

        self.assertEqual(first, second)
        self.assertEqual(len(first["results"]), 2)
        movie_res, tv_res = first["results"]
        self.assertEqual(movie_res["media_type"], MediaTypes.MOVIE.value)
        self.assertEqual(movie_res["vote_count"], 27000)
        self.assertEqual(movie_res["popularity"], 61.4)
        self.assertEqual(tv_res["media_type"], MediaTypes.TV.value)
        self.assertEqual(tv_res["origin_country"], ["US"])


class QueueImporterTests(TestCase):
    """Test importing Queue CSV exports."""

    def setUp(self):
        cache.clear()
        self.user = get_user_model().objects.create_user(
            username="queue-user",
            password="password123",
        )
        self.tmdb_enabled_patch = patch(
            "app.providers.tmdb.enabled",
            return_value=True,
        )
        self.tmdb_enabled_patch.start()
        self.addCleanup(self.tmdb_enabled_patch.stop)

    @patch("app.providers.tmdb.enabled", return_value=False)
    def test_requires_configured_tmdb(self, _mock_enabled):
        csv_file = io.BytesIO(
            _build_queue_csv(
                ("LOVE", "The Shawshank Redemption", "2025-01-06 22:28:10.620669", ""),
            ),
        )
        with self.assertRaises(MediaImportError):
            importer(csv_file, self.user, "new")

    def test_invalid_headers_raise_media_import_error(self):
        csv_file = io.BytesIO(
            _build_queue_csv(
                ("foo", "bar"),
                headers=("wrong", "columns"),
            ),
        )
        with self.assertRaises(MediaImportError):
            importer(csv_file, self.user, "new")

    @patch("integrations.imports.queue.QueueImporter._get_metadata")
    @patch("app.providers.tmdb.search_multi")
    def test_actions_map_ratings_and_preserve_comments_and_utc_timestamps(
        self,
        mock_search_multi,
        mock_get_metadata,
    ):
        catalog = {
            "American Beauty": _search_result(14, "movie", "American Beauty"),
            "Drop": _search_result(100, "movie", "Drop"),
            "The Shawshank Redemption": _search_result(
                278,
                "movie",
                "The Shawshank Redemption",
            ),
            "Speak No Evil": _search_result(833339, "movie", "Speak No Evil"),
            "Vampire Hunter D": _search_result(15999, "movie", "Vampire Hunter D"),
            "Watched Film": _search_result(9003, "movie", "Watched Film"),
            "Dexter": _search_result(1405, "tv", "Dexter"),
            "JoJo's Bizarre Adventure": _search_result(
                45790,
                "tv",
                "JoJo's Bizarre Adventure",
            ),
            "Paused Show": _search_result(9001, "tv", "Paused Show"),
            "Dropped Film": _search_result(9002, "movie", "Dropped Film"),
        }
        mock_search_multi.side_effect = lambda query, **_kwargs: {
            "results": [catalog[query]] if query in catalog else [],
        }
        mock_get_metadata.side_effect = lambda _mt, _id, title: {
            "title": title,
            "image": "poster.jpg",
        }

        multiline_comment = (
            "Most stupid ending I\u2019ve ever seen\n"
            "Survival skills of a dead cat"
        )
        emoji_comment = "I love buff gay men fight with imaginary powers👍"

        csv_file = io.BytesIO(
            _build_queue_csv(
                ("LIKE", "American Beauty", "2025-10-08 21:14:39.125678", ""),
                ("MEH", "Drop", "2025-04-19 09:07:12.492139", ""),
                ("LOVE", "The Shawshank Redemption", "2025-01-06 22:28:10.620669", ""),
                ("DISLIKE", "Speak No Evil", "2025-09-13 22:33:10.60513", multiline_comment),
                ("QUEUE", "Vampire Hunter D", "2025-02-05 23:05:42.851703", ""),
                ("WATCHED", "Watched Film", "2025-02-10 12:00:00", ""),
                ("WATCHING", "Dexter", "2025-09-09 22:08:58.535767", ""),
                ("LOVE", "JoJo's Bizarre Adventure", "2025-01-06 22:27:45.960553", emoji_comment),
                ("PAUSED", "Paused Show", "2025-03-01 10:00:00", "On break"),
                ("DROPPED", "Dropped Film", "2025-04-01 12:00:00", "Not for me"),
                ("UNKNOWN", "Ignored Title", "2025-01-01 00:00:00", ""),
            ),
        )

        with patch.object(TV, "_completed") as mock_tv_completed:
            counts, warnings = importer(csv_file, self.user, "new")

        self.assertEqual(counts[MediaTypes.MOVIE.value], 7)
        self.assertEqual(counts[MediaTypes.TV.value], 3)
        self.assertIn("unrecognized Queue action 'UNKNOWN'", warnings)
        # Only JoJo's Bizarre Adventure is Completed among TV rows.
        mock_tv_completed.assert_called_once()

        american_beauty = Movie.objects.get(user=self.user, item__media_id="14")
        self.assertEqual(american_beauty.status, Status.COMPLETED.value)
        self.assertEqual(american_beauty.score, Decimal("8.0"))

        drop = Movie.objects.get(user=self.user, item__media_id="100")
        self.assertEqual(drop.status, Status.COMPLETED.value)
        self.assertEqual(drop.score, Decimal("5.0"))

        shawshank = Movie.objects.get(user=self.user, item__media_id="278")
        self.assertEqual(shawshank.status, Status.COMPLETED.value)
        self.assertEqual(shawshank.score, Decimal("10.0"))
        self.assertEqual(shawshank.progress, 1)
        self.assertEqual(
            shawshank.end_date,
            datetime(2025, 1, 6, 22, 28, 10, 620669, tzinfo=UTC),
        )

        speak_no_evil = Movie.objects.get(user=self.user, item__media_id="833339")
        self.assertEqual(speak_no_evil.status, Status.COMPLETED.value)
        self.assertEqual(speak_no_evil.score, Decimal("3.0"))
        self.assertEqual(speak_no_evil.notes, multiline_comment)

        vampire = Movie.objects.get(user=self.user, item__media_id="15999")
        self.assertEqual(vampire.status, Status.PLANNING.value)
        self.assertIsNone(vampire.score)
        self.assertIsNone(vampire.end_date)
        self.assertEqual(vampire.progress, 0)

        watched = Movie.objects.get(user=self.user, item__media_id="9003")
        self.assertEqual(watched.status, Status.COMPLETED.value)
        self.assertIsNone(watched.score)

        dropped = Movie.objects.get(user=self.user, item__media_id="9002")
        self.assertEqual(dropped.status, Status.DROPPED.value)
        self.assertIsNone(dropped.score)
        self.assertEqual(dropped.notes, "Not for me")
        self.assertIsNone(dropped.end_date)

        dexter = TV.objects.get(user=self.user, item__media_id="1405")
        self.assertEqual(dexter.status, Status.IN_PROGRESS.value)
        self.assertIsNone(dexter.score)
        self.assertEqual(
            dexter.history.latest().history_date,
            datetime(2025, 9, 9, 22, 8, 58, 535767, tzinfo=UTC),
        )

        jojo = TV.objects.get(user=self.user, item__media_id="45790")
        self.assertEqual(jojo.status, Status.COMPLETED.value)
        self.assertEqual(jojo.score, Decimal("10.0"))
        self.assertEqual(jojo.notes, emoji_comment)
        self.assertEqual(
            jojo.history.latest().history_date,
            datetime(2025, 1, 6, 22, 27, 45, 960553, tzinfo=UTC),
        )

        paused = TV.objects.get(user=self.user, item__media_id="9001")
        self.assertEqual(paused.status, Status.PAUSED.value)
        self.assertIsNone(paused.score)
        self.assertEqual(paused.notes, "On break")

    @override_settings(TMDB_LANG="de-DE")
    @patch("integrations.imports.queue.QueueImporter._get_metadata")
    @patch("app.providers.tmdb.search_multi")
    def test_search_multi_disambiguates_and_falls_back_from_english_to_default_lang(
        self,
        mock_search_multi,
        mock_get_metadata,
    ):
        def fake_search_multi(query, page=1, language=None):
            if query == "The Boys":
                return {
                    "results": [
                        _search_result(
                            99999,
                            "movie",
                            "The Boys",
                            vote_count=12,
                            popularity=1.2,
                            year=1962,
                        ),
                        _search_result(
                            76479,
                            "tv",
                            "The Boys",
                            vote_count=10500,
                            popularity=185.0,
                            year=2019,
                        ),
                    ],
                }
            if query == "Der Junge und der Reiher":
                if language == "en-US":
                    return {
                        "results": [
                            _search_result(
                                508883,
                                "movie",
                                "The Boy and the Heron",
                                original_title="君たちはどう生きるか",
                                localized_title="The Boy and the Heron",
                            ),
                        ],
                    }
                return {
                    "results": [
                        _search_result(
                            508883,
                            "movie",
                            "Der Junge und der Reiher",
                            vote_count=2000,
                        ),
                    ],
                }
            return {"results": []}

        mock_search_multi.side_effect = fake_search_multi
        mock_get_metadata.side_effect = lambda _mt, _id, title: {
            "title": title,
            "image": "poster.jpg",
        }

        csv_file = io.BytesIO(
            _build_queue_csv(
                ("LOVE", "The Boys", "2025-01-06 22:27:33.002709", ""),
                ("LIKE", "Der Junge und der Reiher", "2025-01-06 22:40:18.070479", ""),
                ("LIKE", "Nonexistent Film Title", "2025-01-06 22:00:00", ""),
            ),
        )

        with patch.object(TV, "_completed"):
            counts, warnings = importer(csv_file, self.user, "new")

        self.assertEqual(counts[MediaTypes.TV.value], 1)
        self.assertEqual(counts[MediaTypes.MOVIE.value], 1)
        self.assertTrue(
            TV.objects.filter(user=self.user, item__media_id="76479").exists(),
        )
        self.assertTrue(
            Movie.objects.filter(user=self.user, item__media_id="508883").exists(),
        )
        self.assertIn("Nonexistent Film Title: no matching movie or TV show", warnings)

    @patch("integrations.imports.queue.QueueImporter._get_metadata")
    @patch("app.providers.tmdb.search_multi")
    def test_duplicate_titles_warn_merge_comments_and_pick_highest_status(
        self,
        mock_search_multi,
        mock_get_metadata,
    ):
        mock_search_multi.return_value = {
            "results": [_search_result(8587, "movie", "The Lion King")],
        }
        mock_get_metadata.return_value = {
            "title": "The Lion King",
            "image": "lion.jpg",
        }

        csv_file = io.BytesIO(
            _build_queue_csv(
                ("QUEUE", "The Lion King", "2025-01-06 22:32:36.138373", "Original watch"),
                ("LIKE", "The Lion King", "2025-01-06 22:33:00.564614", "Second note"),
            ),
        )

        counts, warnings = importer(csv_file, self.user, "new")

        self.assertEqual(counts, {MediaTypes.MOVIE.value: 1})
        self.assertIn("appeared 2 times in the Queue CSV", warnings)
        movie = Movie.objects.get(user=self.user, item__media_id="8587")
        self.assertEqual(movie.status, Status.COMPLETED.value)
        self.assertEqual(movie.notes, "Original watch\n\nSecond note")
        self.assertEqual(movie.score, Decimal("8.0"))

    @patch("integrations.imports.queue.QueueImporter._get_metadata")
    @patch("app.providers.tmdb.search_multi")
    def test_modes_new_overwrite_and_watchlist(
        self,
        mock_search_multi,
        mock_get_metadata,
    ):
        item = Item.objects.create(
            media_id="550",
            source=Sources.TMDB.value,
            media_type=MediaTypes.MOVIE.value,
            title="Fight Club",
        )
        Movie.objects.create(
            item=item,
            user=self.user,
            status=Status.PLANNING.value,
            notes="Old note",
            score=8,
        )

        mock_search_multi.side_effect = lambda query, **_kwargs: {
            "results": [
                _search_result(550, "movie", "Fight Club")
                if query == "Fight Club"
                else _search_result(15999, "movie", "Vampire Hunter D"),
            ],
        }
        mock_get_metadata.side_effect = lambda _mt, _id, title: {
            "title": title,
            "image": "poster.jpg",
        }

        # Watchlist-only scope ignores LOVE rows without calling TMDB search for them.
        watchlist_csv = io.BytesIO(
            _build_queue_csv(
                ("LOVE", "Fight Club", "2025-01-06 22:00:00", "Should skip"),
                ("QUEUE", "Vampire Hunter D", "2025-02-05 23:05:42", "Watch soon"),
            ),
        )
        with helpers.watchlist_only_scope(True):
            counts, _ = importer(watchlist_csv, self.user, "new")
        self.assertEqual(counts, {MediaTypes.MOVIE.value: 1})
        mock_search_multi.assert_called_once_with(
            "Vampire Hunter D",
            page=1,
            language="en-US",
        )

        # "new" mode skips existing Fight Club.
        new_csv = io.BytesIO(
            _build_queue_csv(
                ("LOVE", "Fight Club", "2025-01-06 22:00:00", "New note"),
            ),
        )
        counts, _ = importer(new_csv, self.user, "new")
        self.assertEqual(counts, {})
        existing = Movie.objects.get(user=self.user, item=item)
        self.assertEqual(existing.status, Status.PLANNING.value)
        self.assertEqual(existing.score, 8)

        # "overwrite" mode replaces Fight Club with Completed, score=10, new notes.
        overwrite_csv = io.BytesIO(
            _build_queue_csv(
                ("LOVE", "Fight Club", "2025-01-06 22:00:00", "Updated note"),
            ),
        )
        counts, _ = importer(overwrite_csv, self.user, "overwrite")
        self.assertEqual(counts, {MediaTypes.MOVIE.value: 1})
        replaced = Movie.objects.get(user=self.user, item=item)
        self.assertEqual(replaced.status, Status.COMPLETED.value)
        self.assertEqual(replaced.notes, "Updated note")
        self.assertEqual(replaced.score, Decimal("10.0"))

    @patch("app.services.grouped_anime.AnimeRouteResolver.route_for_show", return_value="grouped")
    @patch("integrations.imports.queue.QueueImporter._get_metadata")
    @patch("app.providers.tmdb.search_multi")
    def test_grouped_anime_show_routes_to_anime_bucket(
        self,
        mock_search_multi,
        mock_get_metadata,
        _mock_route,
    ):
        self.user.anime_enabled = True
        self.user.save(update_fields=["anime_enabled"])

        mock_search_multi.return_value = {
            "results": [_search_result(45790, "tv", "JoJo's Bizarre Adventure")],
        }
        mock_get_metadata.return_value = {
            "title": "JoJo's Bizarre Adventure",
            "image": "jojo.jpg",
        }

        csv_file = io.BytesIO(
            _build_queue_csv(
                ("LOVE", "JoJo's Bizarre Adventure", "2025-01-06 22:27:45.960553", "Great"),
            ),
        )
        with patch.object(TV, "_completed"):
            counts, warnings = importer(csv_file, self.user, "new")

        self.assertEqual(warnings, "")
        self.assertEqual(counts, {MediaTypes.TV.value: 1})
        tv = TV.objects.get(user=self.user, item__media_id="45790")
        self.assertEqual(tv.item.library_media_type, MediaTypes.ANIME.value)


class QueueImportWiringTests(TestCase):
    """Test Celery task, web view, provider page, and REST API wiring for Queue."""

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="queue-web-user",
            password="password123",
        )
        self.client.force_login(self.user)
        self.auth_headers = {"HTTP_X_API_KEY": self.user.token}

    def test_task_registered(self):
        self.assertEqual(tasks.import_queue.name, "Import from Queue")
        self.assertIn("Import from Queue", celery_app.tasks)

    def test_web_view_requires_file(self):
        response = self.client.post(reverse("import_queue"), {"mode": "new"})
        self.assertEqual(response.status_code, HTTP.FOUND)

    def test_web_view_queues_task(self):
        upload = io.BytesIO(_build_queue_csv(("LOVE", "Inception", "2025-01-01 00:00:00", "")))
        upload.name = "queue.csv"
        with patch("integrations.tasks.import_queue.delay") as mock_delay:
            response = self.client.post(
                reverse("import_queue"),
                {"mode": "new", "queue_csv": upload},
            )
        self.assertEqual(response.status_code, HTTP.FOUND)
        mock_delay.assert_called_once()
        self.addCleanup(discard_staged_upload, mock_delay.call_args.kwargs["file"])

    def test_provider_detail_import_page_renders(self):
        response = self.client.get(
            reverse("provider_detail", args=["queue"]),
            {"tab": "import"},
        )
        self.assertEqual(response.status_code, HTTP.OK)
        self.assertContains(response, reverse("import_queue"))

    def test_api_import_dispatch_and_provider_file_import(self):
        upload = io.BytesIO(_build_queue_csv(("QUEUE", "Inception", "2025-01-01 00:00:00", "")))
        upload.name = "queue.csv"
        with patch("api.fork_views_integrations.tasks.import_queue.delay") as mock_delay:
            mock_delay.return_value.id = "queue-task-1"
            dispatch_response = self.client.post(
                reverse("api_import_dispatch", args=("queue",)),
                {"file": upload, "mode": "new"},
                **self.auth_headers,
            )
        self.assertEqual(dispatch_response.status_code, HTTP.ACCEPTED)
        self.assertEqual(dispatch_response.json()["task_id"], "queue-task-1")
        self.addCleanup(discard_staged_upload, mock_delay.call_args.kwargs["file"])

        with patch("integrations.upload_staging.enqueue_staged_task") as mock_enqueue:
            mock_enqueue.return_value.id = "queue-task-2"
            provider_response = self.client.post(
                reverse("api_provider_file_import", args=("queue",)),
                data={
                    "name": "queue.csv",
                    "content": "action,title,m_updated_at,comment\nQUEUE,Inception,2025-01-01 00:00:00,\n",
                    "mode": "new",
                },
                content_type="application/json",
                **self.auth_headers,
            )
        self.assertEqual(provider_response.status_code, HTTP.ACCEPTED)
        self.assertEqual(provider_response.json()["task_id"], "queue-task-2")
