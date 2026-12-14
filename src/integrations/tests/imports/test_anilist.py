import json
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, tag
from django.urls import reverse

from app.models import (
    Anime,
    DeletedMedia,
    Item,
    Manga,
    MediaTypes,
    Sources,
    Status,
)
from integrations import external_references
from integrations.imports import (
    anilist,
    helpers,
)
from integrations.models import ExternalReference, ExternalReferenceReviewStatus

mock_path = Path(__file__).resolve().parent.parent / "mock_data"
app_mock_path = (
    Path(__file__).resolve().parent.parent.parent.parent / "app" / "tests" / "mock_data"
)


class ImportAniList(TestCase):
    """Test importing media from AniList."""

    def setUp(self):
        """Create user for the tests."""
        self.credentials = {"username": "test", "password": "12345"}
        self.user = get_user_model().objects.create_user(**self.credentials)

    @patch("requests.Session.post")
    def test_unrated_entries_and_repeats_have_no_score(self, mock_request):
        with Path(mock_path / "import_anilist.json").open() as file:
            response = json.load(file)
        for media_type in ("anime", "manga"):
            entry = response["data"][media_type]["lists"][0]["entries"][0]
            entry["score"] = 0
            entry["repeat"] = 1
            importer = anilist.AniListImporter(None, self.user, "new", "test")
            importer._process_entry(entry, media_type)
            self.assertEqual(
                [row.score for row in importer.bulk_media[media_type]], [None, None]
            )
        mock_request.return_value.json.return_value = response

        anilist.importer(None, self.user, "new", "bloodthirstiness")

        for model in (Anime, Manga):
            rows = model.objects.filter(user=self.user, score__isnull=True)
            self.assertGreaterEqual(rows.count(), 1)

    @patch("requests.Session.post")
    def test_import_anilist_public(self, mock_request):
        """Basic test importing anime and manga from AniList."""
        with Path(mock_path / "import_anilist.json").open() as file:
            anilist_response = json.load(file)
        mock_request.return_value.json.return_value = anilist_response

        anilist.importer(None, self.user, "new", "bloodthirstiness")

        self.assertEqual(Anime.objects.filter(user=self.user).count(), 4)
        self.assertEqual(Manga.objects.filter(user=self.user).count(), 3)
        self.assertEqual(
            Anime.objects.get(user=self.user, item__title="FLCL").status,
            Status.PAUSED.value,
        )
        self.assertEqual(
            Manga.objects.filter(user=self.user, item__title="One Punch-Man")
            .first()
            .score,
            9,
        )
        self.assertEqual(
            Anime.objects.get(user=self.user, item__title="FLCL")
            .history.first()
            .history_date,
            datetime(2025, 6, 4, 10, 11, 17, tzinfo=UTC),
        )

    @patch("requests.Session.post")
    def test_import_does_not_bring_back_a_deleted_anime(self, mock_request):
        """An anime the user deleted by hand stays deleted across syncs (#1133)."""
        with Path(mock_path / "import_anilist.json").open() as file:
            anilist_response = json.load(file)
        mock_request.return_value.json.return_value = anilist_response
        DeletedMedia.objects.create(
            user=self.user,
            media_type=MediaTypes.ANIME.value,
            source=Sources.MAL.value,
            media_id="227",
        )

        anilist.importer(None, self.user, "new", "bloodthirstiness")

        self.assertEqual(Anime.objects.filter(user=self.user).count(), 3)
        self.assertFalse(
            Anime.objects.filter(user=self.user, item__title="FLCL").exists(),
        )

    @patch("requests.Session.post")
    def test_import_anilist_private(self, mock_request):
        """Basic test importing anime and manga from AniList."""
        with Path(mock_path / "import_anilist.json").open() as file:
            anilist_response = json.load(file)
        mock_request.return_value.json.return_value = anilist_response

        anilist.importer(
            helpers.encrypt("token"),
            self.user,
            "new",
            "username",
        )

        self.assertEqual(Anime.objects.filter(user=self.user).count(), 4)
        self.assertEqual(Manga.objects.filter(user=self.user).count(), 3)
        self.assertEqual(
            Anime.objects.get(user=self.user, item__title="FLCL").status,
            Status.PAUSED.value,
        )
        self.assertEqual(
            Manga.objects.filter(user=self.user, item__title="One Punch-Man")
            .first()
            .score,
            9,
        )
        self.assertEqual(
            Anime.objects.get(user=self.user, item__title="FLCL")
            .history.first()
            .history_date,
            datetime(2025, 6, 4, 10, 11, 17, tzinfo=UTC),
        )

    @tag("network")
    def test_user_not_found(self):
        """Test that an error is raised if the user is not found.

        Unlike its neighbours this one does not patch the session, so it asks
        AniList about a made-up user for real. AniList answers a bare 403 when
        it feels like it, which surfaces as the wrong exception type and fails
        the run for reasons that have nothing to do with the change under test.
        """
        self.assertRaises(
            helpers.MediaImportError,
            anilist.importer,
            None,
            self.user,
            "new",
            "fhdsufdsu",
        )

    @staticmethod
    def _anilist_entry(
        *,
        anilist_id,
        title,
        id_mal=None,
        status="COMPLETED",
        score=8.5,
        progress=12,
        repeat=0,
        notes="",
        episodes=12,
    ):
        return {
            "media": {
                "id": anilist_id,
                "title": {"userPreferred": title},
                "coverImage": {"large": "https://example.com/cover.jpg"},
                "idMal": id_mal,
                "episodes": episodes,
                "chapters": None,
            },
            "status": status,
            "score": score,
            "progress": progress,
            "startedAt": {"year": 2025, "month": 1, "day": 2},
            "completedAt": {"year": 2025, "month": 1, "day": 10},
            "updatedAt": 1736510400,
            "repeat": repeat,
            "notes": notes,
        }

    @patch("requests.Session.post")
    def test_unmatched_entries_queue_for_review_and_matched_entries_do_not(
        self,
        mock_request,
    ):
        """Only entries missing idMal create needs_review ExternalReferences."""
        mock_request.return_value.json.return_value = {
            "data": {
                "anime": {
                    "lists": [
                        {
                            "isCustomList": False,
                            "entries": [
                                self._anilist_entry(
                                    anilist_id=100,
                                    title="Matched Anime",
                                    id_mal=999,
                                ),
                                self._anilist_entry(
                                    anilist_id=101,
                                    title="Unmatched Donghua",
                                    id_mal=None,
                                ),
                            ],
                        }
                    ]
                },
                "manga": {
                    "lists": [
                        {
                            "isCustomList": False,
                            "entries": [
                                self._anilist_entry(
                                    anilist_id=202,
                                    title="Solo Webtoon",
                                    id_mal=None,
                                    progress=45,
                                )
                            ],
                        }
                    ]
                },
            }
        }

        counts, warnings = anilist.importer(None, self.user, "new", "MyUser")

        self.assertEqual(counts["anime"], 1)
        self.assertEqual(counts.get("manga", 0), 0)
        self.assertIn("Unmatched Donghua: No matching MAL ID.", warnings)
        self.assertIn("Solo Webtoon: No matching MAL ID.", warnings)

        refs = list(
            ExternalReference.objects.filter(
                user=self.user,
                integration="anilist",
            ).order_by("media_type")
        )
        self.assertEqual(len(refs), 2)
        self.assertEqual(
            [(r.media_type, r.source_account, r.external_identity, r.review_status) for r in refs],
            [
                ("anime", "myuser", "101", ExternalReferenceReviewStatus.NEEDS_REVIEW.value),
                ("manga", "myuser", "202", ExternalReferenceReviewStatus.NEEDS_REVIEW.value),
            ],
        )
        self.assertEqual(refs[0].metadata["title"], "Unmatched Donghua")
        self.assertEqual(refs[1].metadata["title"], "Solo Webtoon")

    @patch("requests.Session.post")
    def test_manual_remap_imports_anime_and_manga_without_mal_id(self, mock_request):
        """Saved manual remaps import unmatched AniList entries onto target items."""
        anime_target = Item.objects.create(
            media_id="5114",
            source=Sources.MAL.value,
            media_type=MediaTypes.ANIME.value,
            title="Fullmetal Alchemist: Brotherhood",
        )
        manga_target = Item.objects.create(
            media_id="151349",
            source=Sources.MANGAUPDATES.value,
            media_type=MediaTypes.MANGA.value,
            title="Solo Webtoon",
        )
        anime_ref = external_references.save_observation(
            self.user,
            "anilist",
            "myuser",
            "anilist_media_id",
            101,
            MediaTypes.ANIME.value,
            matched_item=None,
            metadata={"title": "Unmatched Donghua"},
            needs_review=True,
        )
        manga_ref = external_references.save_observation(
            self.user,
            "anilist",
            "myuser",
            "anilist_media_id",
            202,
            MediaTypes.MANGA.value,
            matched_item=None,
            metadata={"title": "Solo Webtoon"},
            needs_review=True,
        )
        external_references.save_correction(
            [anime_ref.pk],
            user=self.user,
            destination=anime_target,
        )
        external_references.save_correction(
            [manga_ref.pk],
            user=self.user,
            destination=manga_target,
        )

        mock_request.return_value.json.return_value = {
            "data": {
                "anime": {
                    "lists": [
                        {
                            "isCustomList": False,
                            "entries": [
                                self._anilist_entry(
                                    anilist_id=101,
                                    title="Unmatched Donghua",
                                    id_mal=None,
                                    score=9,
                                    progress=64,
                                    notes="great",
                                )
                            ],
                        }
                    ]
                },
                "manga": {
                    "lists": [
                        {
                            "isCustomList": False,
                            "entries": [
                                self._anilist_entry(
                                    anilist_id=202,
                                    title="Solo Webtoon",
                                    id_mal=None,
                                    status="CURRENT",
                                    score=8,
                                    progress=45,
                                )
                            ],
                        }
                    ]
                },
            }
        }

        counts, warnings = anilist.importer(None, self.user, "new", "MYUSER")

        self.assertEqual(warnings, "")
        self.assertEqual(counts["anime"], 1)
        self.assertEqual(counts["manga"], 1)
        anime_row = Anime.objects.get(user=self.user, item=anime_target)
        self.assertEqual(anime_row.progress, 64)
        self.assertEqual(anime_row.score, 9)
        self.assertEqual(anime_row.notes, "great")
        manga_row = Manga.objects.get(user=self.user, item=manga_target)
        self.assertEqual(manga_row.progress, 45)
        self.assertEqual(manga_row.status, Status.IN_PROGRESS.value)

    @patch("requests.Session.post")
    def test_ignored_entry_silences_warning_and_later_mal_id_clears_review(
        self,
        mock_request,
    ):
        """Ignored entries stay quiet and newly matched entries drop stale reviews."""
        ExternalReference.objects.create(
            user=self.user,
            integration="anilist",
            source_account="myuser",
            external_namespace="anilist_media_id",
            external_identity="101",
            media_type=MediaTypes.ANIME.value,
            metadata={"title": "Ignored Title"},
            review_status=ExternalReferenceReviewStatus.IGNORED.value,
        )
        stale_ref = ExternalReference.objects.create(
            user=self.user,
            integration="anilist",
            source_account="myuser",
            external_namespace="anilist_media_id",
            external_identity="202",
            media_type=MediaTypes.MANGA.value,
            metadata={"title": "Now Matched Manga"},
            review_status=ExternalReferenceReviewStatus.NEEDS_REVIEW.value,
        )
        mock_request.return_value.json.return_value = {
            "data": {
                "anime": {
                    "lists": [
                        {
                            "isCustomList": False,
                            "entries": [
                                self._anilist_entry(
                                    anilist_id=101,
                                    title="Ignored Title",
                                    id_mal=None,
                                )
                            ],
                        }
                    ]
                },
                "manga": {
                    "lists": [
                        {
                            "isCustomList": False,
                            "entries": [
                                self._anilist_entry(
                                    anilist_id=202,
                                    title="Now Matched Manga",
                                    id_mal=777,
                                    progress=10,
                                )
                            ],
                        }
                    ]
                },
            }
        }

        counts, warnings = anilist.importer(None, self.user, "new", "myuser")

        self.assertEqual(warnings, "")
        self.assertEqual(counts.get("anime", 0), 0)
        self.assertEqual(counts["manga"], 1)
        self.assertFalse(ExternalReference.objects.filter(pk=stale_ref.pk).exists())
        self.assertTrue(
            Manga.objects.filter(
                user=self.user,
                item__source=Sources.MAL.value,
                item__media_id="777",
            ).exists()
        )

    @patch("app.providers.services.search")
    def test_anilist_activity_and_match_reference_map_web_flow(self, mock_search):
        """AniList Activity tab lists unmatched items and web remap saves provider picks."""
        self.client.force_login(self.user)
        anime_ref = ExternalReference.objects.create(
            user=self.user,
            integration="anilist",
            source_account="myuser",
            external_namespace="anilist_media_id",
            external_identity="101",
            media_type=MediaTypes.ANIME.value,
            metadata={"title": "Unmatched Donghua"},
            review_status=ExternalReferenceReviewStatus.NEEDS_REVIEW.value,
        )
        manga_ref = ExternalReference.objects.create(
            user=self.user,
            integration="anilist",
            source_account="myuser",
            external_namespace="anilist_media_id",
            external_identity="202",
            media_type=MediaTypes.MANGA.value,
            metadata={"title": "Solo Webtoon"},
            review_status=ExternalReferenceReviewStatus.NEEDS_REVIEW.value,
        )

        activity = self.client.get(
            f"{reverse('provider_detail', args=['anilist'])}?tab=activity"
        )
        self.assertEqual(activity.status_code, 200)
        self.assertContains(activity, "Matching review")
        self.assertContains(activity, "Map anime")
        self.assertContains(activity, "Map manga")
        self.assertContains(activity, reverse("match_reference_map", args=[anime_ref.pk]))
        self.assertContains(activity, reverse("match_reference_map", args=[manga_ref.pk]))

        mock_search.return_value = {
            "results": [
                {
                    "media_id": "151349",
                    "title": "Solo Webtoon",
                    "year": 2020,
                    "image": "https://example.com/solo.jpg",
                }
            ]
        }
        map_url = reverse("match_reference_map", args=[manga_ref.pk])
        page = self.client.get(
            map_url,
            {"q": "Solo Webtoon", "provider": Sources.MANGAUPDATES.value},
        )
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Map manga")
        self.assertContains(page, "Solo Webtoon")
        mock_search.assert_called_with(
            MediaTypes.MANGA.value,
            "Solo Webtoon",
            1,
            source=Sources.MANGAUPDATES.value,
            user=self.user,
        )

        response = self.client.post(
            map_url,
            {
                "q": "Solo Webtoon",
                "provider": Sources.MANGAUPDATES.value,
                "destination_media_id": "151349",
            },
        )
        self.assertRedirects(
            response,
            f"{reverse('provider_detail', args=['anilist'])}?tab=activity",
        )
        manga_ref.refresh_from_db()
        self.assertEqual(
            manga_ref.review_status,
            ExternalReferenceReviewStatus.CORRECTED.value,
        )
        self.assertEqual(manga_ref.corrected_item.source, Sources.MANGAUPDATES.value)
        self.assertEqual(manga_ref.corrected_item.media_id, "151349")

        updated_activity = self.client.get(
            f"{reverse('provider_detail', args=['anilist'])}?tab=activity"
        )
        self.assertContains(updated_activity, "Saved match decisions")
        self.assertContains(updated_activity, "→ Solo Webtoon")

    @patch("requests.Session.post")
    def test_smart_overwrite_updates_manual_manga_in_place_and_preserves_floppy_fields(
        self,
        mock_request,
    ):
        """Smart overwrite updates progress/status in place without deleting rows or wiping Floppy-only data."""
        item = Item.objects.create(
            media_id="151349",
            source=Sources.MANGAUPDATES.value,
            media_type=MediaTypes.MANGA.value,
            title="Solo Webtoon",
        )
        ref = external_references.save_observation(
            self.user,
            "anilist",
            "myuser",
            "anilist_media_id",
            202,
            MediaTypes.MANGA.value,
            matched_item=None,
            metadata={"title": "Solo Webtoon"},
            needs_review=True,
        )
        external_references.save_correction([ref.pk], user=self.user, destination=item)

        manual_start = datetime(2025, 3, 1, tzinfo=UTC)
        manual_row = Manga.objects.create(
            user=self.user,
            item=item,
            status=Status.IN_PROGRESS.value,
            progress=12,
            score=8.5,
            start_date=manual_start,
            notes="Floppy personal note",
            reading_time=120,
            entry_source="manual",
        )

        entry = self._anilist_entry(
            anilist_id=202,
            title="Solo Webtoon",
            id_mal=None,
            status="CURRENT",
            score=0,
            progress=45,
            notes="",
        )
        entry["startedAt"] = {"year": None, "month": None, "day": None}
        entry["completedAt"] = {"year": None, "month": None, "day": None}
        mock_request.return_value.json.return_value = {
            "data": {
                "anime": {"lists": []},
                "manga": {"lists": [{"isCustomList": False, "entries": [entry]}]},
            }
        }

        counts, warnings = anilist.importer(None, self.user, "overwrite", "myuser")

        self.assertEqual(warnings, "")
        self.assertEqual(counts, {"manga": 1})
        self.assertEqual(Manga.objects.filter(user=self.user, item=item).count(), 1)
        manual_row.refresh_from_db()
        self.assertEqual(manual_row.progress, 45)
        self.assertEqual(manual_row.status, Status.IN_PROGRESS.value)
        # Floppy-only fields are preserved when AniList leaves them blank.
        self.assertEqual(float(manual_row.score), 8.5)
        self.assertEqual(manual_row.notes, "Floppy personal note")
        self.assertEqual(manual_row.reading_time, 120)
        self.assertEqual(manual_row.entry_source, "manual")
        self.assertEqual(manual_row.start_date.date(), manual_start.date())

        # Re-running with unchanged AniList state is a no-op (zero updates).
        counts_again, _ = anilist.importer(None, self.user, "overwrite", "myuser")
        self.assertEqual(counts_again, {})

    @patch("requests.Session.post")
    def test_smart_overwrite_protects_floppy_reread_and_tracks_anilist_reread(
        self,
        mock_request,
    ):
        """Smart overwrite never clobbers a Floppy-only reread and appends AniList rereads safely."""
        item = Item.objects.create(
            media_id="777",
            source=Sources.MAL.value,
            media_type=MediaTypes.MANGA.value,
            title="Berserk",
        )
        first_finish = datetime(2024, 5, 1, tzinfo=UTC)
        first_read = Manga.objects.create(
            user=self.user,
            item=item,
            status=Status.COMPLETED.value,
            progress=100,
            score=10,
            end_date=first_finish,
            notes="First read",
        )
        floppy_reread = Manga.objects.create(
            user=self.user,
            item=item,
            status=Status.IN_PROGRESS.value,
            progress=15,
            notes="Floppy reread",
        )

        # Case 1: AniList still reports a single Completed run (repeat=0) ->
        # Floppy's manual reread must NOT be overwritten or deleted.
        completed_entry = self._anilist_entry(
            anilist_id=303,
            title="Berserk",
            id_mal=777,
            status="COMPLETED",
            score=10,
            progress=100,
            repeat=0,
            notes="",
        )
        completed_entry["startedAt"] = {"year": None, "month": None, "day": None}
        completed_entry["completedAt"] = {"year": 2024, "month": 5, "day": 1}
        mock_request.return_value.json.return_value = {
            "data": {
                "anime": {"lists": []},
                "manga": {"lists": [{"isCustomList": False, "entries": [completed_entry]}]},
            }
        }

        counts, _ = anilist.importer(None, self.user, "overwrite", "myuser")
        self.assertEqual(counts, {})
        self.assertEqual(Manga.objects.filter(user=self.user, item=item).count(), 2)
        floppy_reread.refresh_from_db()
        self.assertEqual(floppy_reread.status, Status.IN_PROGRESS.value)
        self.assertEqual(floppy_reread.progress, 15)
        self.assertEqual(floppy_reread.notes, "Floppy reread")

        # Case 2: User starts rereading on AniList (REPEATING) on a title that
        # only has one Completed row -> keeps the original Completed row intact
        # and appends a new In Progress reread row, then promotes only the
        # reread row on completion.
        anime_item = Item.objects.create(
            media_id="227",
            source=Sources.MAL.value,
            media_type=MediaTypes.ANIME.value,
            title="FLCL",
        )
        original_watch = Anime.objects.create(
            user=self.user,
            item=anime_item,
            status=Status.COMPLETED.value,
            progress=6,
            score=9,
            end_date=first_finish,
            notes="Original watch",
        )
        repeating_entry = self._anilist_entry(
            anilist_id=404,
            title="FLCL",
            id_mal=227,
            status="REPEATING",
            score=9,
            progress=2,
            repeat=0,
            notes="",
            episodes=6,
        )
        repeating_entry["startedAt"] = {"year": None, "month": None, "day": None}
        repeating_entry["completedAt"] = {"year": None, "month": None, "day": None}
        mock_request.return_value.json.return_value = {
            "data": {
                "anime": {"lists": [{"isCustomList": False, "entries": [repeating_entry]}]},
                "manga": {"lists": []},
            }
        }

        anilist.importer(None, self.user, "overwrite", "myuser")
        watches = list(
            Anime.objects.filter(user=self.user, item=anime_item).order_by("created_at", "id")
        )
        self.assertEqual(len(watches), 2)
        self.assertEqual(watches[0].pk, original_watch.pk)
        self.assertEqual(watches[0].status, Status.COMPLETED.value)
        self.assertEqual(watches[0].end_date.date(), first_finish.date())
        self.assertEqual(watches[0].notes, "Original watch")
        self.assertEqual(watches[1].status, Status.IN_PROGRESS.value)
        self.assertEqual(watches[1].progress, 2)

        # Finish the reread on AniList (COMPLETED, repeat=1): promotes only row 2.
        finished_reread = self._anilist_entry(
            anilist_id=404,
            title="FLCL",
            id_mal=227,
            status="COMPLETED",
            score=9.5,
            progress=6,
            repeat=1,
            notes="",
            episodes=6,
        )
        finished_reread["completedAt"] = {"year": 2026, "month": 12, "day": 14}
        mock_request.return_value.json.return_value = {
            "data": {
                "anime": {"lists": [{"isCustomList": False, "entries": [finished_reread]}]},
                "manga": {"lists": []},
            }
        }

        anilist.importer(None, self.user, "overwrite", "myuser")
        watches = list(
            Anime.objects.filter(user=self.user, item=anime_item).order_by("created_at", "id")
        )
        self.assertEqual(len(watches), 2)
        self.assertEqual(watches[0].pk, original_watch.pk)
        self.assertEqual(watches[0].end_date.date(), first_finish.date())
        self.assertEqual(float(watches[0].score), 9.0)
        self.assertEqual(watches[1].status, Status.COMPLETED.value)
        self.assertEqual(watches[1].progress, 6)
        self.assertEqual(float(watches[1].score), 9.5)
        self.assertEqual(watches[1].end_date.date(), datetime(2026, 12, 14, tzinfo=UTC).date())

        # Unrelated Floppy-only items remain untouched.
        first_read.refresh_from_db()
        self.assertEqual(first_read.notes, "First read")
