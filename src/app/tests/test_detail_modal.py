"""Tests for reload-free Detail Modal fragment rendering and modal-aware mutations."""

import json
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from app.models import Item, MediaTypes, Movie, Sources, Status


class DetailModalFragmentTest(TestCase):
    """Detail views render a lightweight fragment when X-Floppy-Detail-Modal is set."""

    def setUp(self):
        self.user = get_user_model().objects.create_user("modal-user", password="x")
        self.client.force_login(self.user)
        self.item = Item.objects.create(
            media_id="modal-movie-1",
            source=Sources.MANUAL.value,
            media_type=MediaTypes.MOVIE.value,
            title="Modal Movie",
            synopsis="Testing modal rendering.",
        )
        self.movie = Movie.objects.create(
            item=self.item,
            user=self.user,
            status=Status.COMPLETED.value,
            progress=1,
            score=9,
        )

    def _detail_url(self):
        return reverse(
            "media_details",
            kwargs={
                "source": Sources.MANUAL.value,
                "media_type": MediaTypes.MOVIE.value,
                "media_id": self.item.media_id,
                "title": "modal-movie",
            },
        )

    def test_full_detail_page_renders_full_document(self):
        response = self.client.get(self._detail_url())
        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        self.assertIn("<!DOCTYPE html>", body)
        self.assertIn('id="sidebar-nav"', body)
        self.assertNotIn("data-detail-modal-document", body)

    def test_modal_detail_header_renders_fragment_without_shell(self):
        response = self.client.get(
            self._detail_url(),
            HTTP_X_FLOPPY_DETAIL_MODAL="1",
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("X-Floppy-Detail-Modal", response.headers.get("Vary", ""))
        body = response.content.decode()
        self.assertNotIn("<!DOCTYPE html>", body)
        self.assertNotIn('id="sidebar-nav"', body)
        self.assertIn("data-detail-modal-document", body)
        self.assertIn("Modal Movie", body)

    def test_delete_media_inside_modal_triggers_in_place_reload_and_card_update(self):
        response = self.client.post(
            reverse("media_delete"),
            {
                "instance_id": str(self.movie.id),
                "media_type": MediaTypes.MOVIE.value,
            },
            HTTP_HX_REQUEST="true",
            HTTP_X_FLOPPY_DETAIL_MODAL="1",
        )
        self.assertEqual(response.status_code, 204)
        self.assertNotIn("HX-Redirect", response.headers)
        triggers = json.loads(response.headers["HX-Trigger"])
        self.assertIn("floppyDetailModalReload", triggers)
        self.assertIn("closeModal", triggers)
        self.assertEqual(
            triggers["floppyCardUpdate"]["cardKey"],
            "media-card-manual-movie-modal-movie-1",
        )
        self.assertIsNone(triggers["floppyCardUpdate"]["status"])
        self.assertFalse(Movie.objects.filter(pk=self.movie.pk).exists())

    def test_sync_metadata_manual_error_inside_modal_shows_toast_without_redirect(self):
        response = self.client.post(
            reverse(
                "sync_metadata",
                kwargs={
                    "source": Sources.MANUAL.value,
                    "media_type": MediaTypes.MOVIE.value,
                    "media_id": self.item.media_id,
                },
            ),
            HTTP_HX_REQUEST="true",
            HTTP_X_FLOPPY_DETAIL_MODAL="1",
        )
        self.assertEqual(response.status_code, 400)
        self.assertNotIn("HX-Redirect", response.headers)
        triggers = json.loads(response.headers["HX-Trigger"])
        self.assertEqual(triggers["showToast"]["type"], "error")

    def test_sync_metadata_success_inside_modal_triggers_reload(self):
        tmdb_item = Item.objects.create(
            media_id="550",
            source=Sources.TMDB.value,
            media_type=MediaTypes.MOVIE.value,
            title="Fight Club",
        )
        with (
            patch(
                "app.metadata_sync_views.services.get_media_metadata",
                return_value={
                    "title": "Fight Club",
                    "image": "",
                    "details": {},
                },
            ),
            patch(
                "app.metadata_sync_views.enrich_synced_item",
                return_value=([], False),
            ),
        ):
            response = self.client.post(
                reverse(
                    "sync_metadata",
                    kwargs={
                        "source": Sources.TMDB.value,
                        "media_type": MediaTypes.MOVIE.value,
                        "media_id": tmdb_item.media_id,
                    },
                ),
                {"next": "/details/tmdb/movie/550/fight-club"},
                HTTP_HX_REQUEST="true",
                HTTP_X_FLOPPY_DETAIL_MODAL="1",
            )
        self.assertEqual(response.status_code, 204)
        self.assertNotIn("HX-Redirect", response.headers)
        triggers = json.loads(response.headers["HX-Trigger"])
        self.assertIn("floppyDetailModalReload", triggers)
        self.assertIn("showToast", triggers)
