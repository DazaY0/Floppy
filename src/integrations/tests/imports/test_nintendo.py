import base64
import hashlib
import json
from datetime import timedelta
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from django_celery_beat.models import PeriodicTask

from app.models import DeletedMedia, Game, Item, MediaTypes, Sources, Status
from integrations import nintendo_api
from integrations.imports import helpers, nintendo
from integrations.models import (
    ExternalReference,
    ExternalReferenceReviewStatus,
    NintendoAccount,
    PlaytimeSnapshot,
)

NINTENDO_RECURRING_TASK_NAME = "Import from Nintendo Switch (Recurring)"


def _response(status=200, payload=None):
    mock = MagicMock()
    mock.status_code = status
    mock.json.return_value = payload if payload is not None else {}
    return mock


class NintendoApiTests(TestCase):
    """Unit tests for the Nintendo Store (znej) OAuth and play-history client."""

    def test_build_authorize_url_uses_pkce_s256_and_percent_encoding(self):
        url, verifier = nintendo_api.build_authorize_url()
        parsed = urlparse(url)
        params = parse_qs(parsed.query)
        expected_challenge = (
            base64.urlsafe_b64encode(
                hashlib.sha256(verifier.encode("ascii")).digest(),
            )
            .rstrip(b"=")
            .decode("ascii")
        )
        self.assertEqual(parsed.netloc, "accounts.nintendo.com")
        self.assertEqual(params["client_id"], [nintendo_api.CLIENT_ID])
        self.assertEqual(params["response_type"], ["session_token_code"])
        self.assertEqual(params["session_token_code_challenge"], [expected_challenge])
        self.assertEqual(params["session_token_code_challenge_method"], ["S256"])
        self.assertNotIn("+", parsed.query)

    def test_extract_session_token_code_parses_fragment_and_rejects_bad_links(self):
        code = nintendo_api.extract_session_token_code(
            "npf5c38e31cd085304b://auth#session_token_code=abc123&state=xyz",
        )
        self.assertEqual(code, "abc123")

        with self.assertRaises(helpers.MediaImportError):
            nintendo_api.extract_session_token_code("https://accounts.nintendo.com/")

    @patch("integrations.nintendo_api.requests.request")
    def test_exchange_session_token_and_get_account_with_jwt_fallback(self, mock_req):
        jwt_payload = base64.urlsafe_b64encode(
            json.dumps({"sub": "nintendo-sub-42"}).encode("utf-8"),
        ).rstrip(b"=").decode("ascii")
        fake_id_token = f"hdr.{jwt_payload}.sig"
        mock_req.side_effect = [
            _response(200, {"session_token": "sess-tok"}),
            _response(200, {"access_token": "acc-tok", "id_token": fake_id_token}),
            _response(500, {}),
        ]

        session_token = nintendo_api.exchange_session_token(
            "npf5c38e31cd085304b://auth#session_token_code=code-1",
            "verifier-1",
        )
        self.assertEqual(session_token, "sess-tok")

        account_id, nickname = nintendo_api.get_account(session_token)
        self.assertEqual(account_id, "nintendo-sub-42")
        self.assertEqual(nickname, "")

    @patch("integrations.nintendo_api.requests.request")
    def test_get_access_token_400_raises_auth_error(self, mock_req):
        mock_req.return_value = _response(400, {"error": "invalid_grant"})
        with self.assertRaises(helpers.ConnectionAuthError):
            nintendo_api.get_access_token("expired-session-token")

    @patch("integrations.nintendo_api.requests.request")
    def test_get_played_games_parses_switch_and_switch2_entries(self, mock_req):
        mock_req.side_effect = [
            _response(200, {"access_token": "acc-tok", "id_token": ""}),
            _response(
                200,
                {
                    "playHistories": [
                        {
                            "titleId": "0400f65024266000",
                            "titleName": "Yakuza Kiwami",
                            "platform": "BEE",
                            "imageUrl": "https://img.test/yakuza.jpg",
                            "totalPlayedMinutes": 1585,
                            "totalPlayedDays": 21,
                            "firstPlayedAt": "2026-10-23T10:29:58Z",
                            "lastPlayedAt": "2026-12-13T15:46:19Z",
                        },
                        {
                            "titleId": "01008d300c50c000",
                            "titleName": "Super Nintendo Entertainment System \u2013 Nintendo Classics",
                            "platform": "HAC",
                            "imageUrl": "",
                            "totalPlayedMinutes": 8,
                            "firstPlayedAt": "2026-11-25T12:59:46Z",
                            "lastPlayedAt": "2026-11-25T13:07:44Z",
                        },
                    ],
                },
            ),
        ]

        games = nintendo_api.get_played_games("sess-tok")

        self.assertEqual(len(games), 2)
        self.assertEqual(games[0]["title_id"], "0400f65024266000")
        self.assertEqual(games[0]["platform"], "BEE")
        self.assertEqual(games[0]["minutes"], 1585)
        self.assertIsNotNone(games[0]["first_played"])
        self.assertIsNotNone(games[0]["last_played"])


class NintendoImporterTests(TestCase):
    """Importer behavior: backlog, snapshot deltas, Switch/Switch 2 merging, and remap."""

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="switch_player",
            password="pw",
        )
        self.account = NintendoAccount.objects.create(
            user=self.user,
            session_token=helpers.encrypt("sess-tok"),
            account_id="nintendo-acct-1",
            nickname="Link",
        )

    def _entry(self, title_id, name, minutes=600, platform="HAC"):
        now = timezone.now()
        return {
            "title_id": title_id,
            "name": name,
            "platform": platform,
            "image_url": "",
            "minutes": minutes,
            "first_played": now - timedelta(days=10),
            "last_played": now - timedelta(hours=1),
        }

    @patch("integrations.imports.nintendo.services.search")
    @patch("integrations.imports.nintendo.nintendo_api.get_played_games")
    def test_imports_backlog_aggregates_switch2_edition_and_scrobbles_delta(
        self,
        mock_played,
        mock_search,
    ):
        def fake_search(_media_type, query, _page, **_kwargs):
            if query == "The Legend of Zelda: Tears of the Kingdom":
                return {
                    "results": [
                        {
                            "media_id": "119388",
                            "title": "The Legend of Zelda: Tears of the Kingdom",
                            "image": "",
                        },
                    ],
                }
            return {"results": []}

        mock_search.side_effect = fake_search
        mock_played.return_value = [
            self._entry("0100f2c0115b6000", "The Legend of Zelda: Tears of the Kingdom", 600, "HAC"),
            self._entry(
                "0400f2c0115b6000",
                "The Legend of Zelda: Tears of the Kingdom \u2013 Nintendo Switch 2 Edition",
                120,
                "BEE",
            ),
        ]

        counts, warnings = nintendo.importer(None, self.user, "new")
        self.assertEqual(warnings, "")
        self.assertEqual(counts["created"], 1)
        games = list(Game.objects.filter(user=self.user))
        self.assertEqual(len(games), 1)
        self.assertEqual(games[0].progress, 720)
        self.assertEqual(
            PlaytimeSnapshot.objects.get(
                user=self.user,
                source="nintendo",
                media_id="119388",
            ).minutes,
            720,
        )

        # Second sync logs only the 45-minute delta.
        mock_played.return_value = [
            self._entry("0100f2c0115b6000", "The Legend of Zelda: Tears of the Kingdom", 600, "HAC"),
            self._entry(
                "0400f2c0115b6000",
                "The Legend of Zelda: Tears of the Kingdom \u2013 Nintendo Switch 2 Edition",
                165,
                "BEE",
            ),
        ]
        counts, _warnings = nintendo.importer(None, self.user, "new")
        self.assertEqual(counts["created"], 1)
        latest = Game.objects.filter(user=self.user).order_by("-id").first()
        self.assertEqual(latest.progress, 45)

    @patch("integrations.imports.nintendo.services.search")
    @patch("integrations.imports.nintendo.nintendo_api.get_played_games")
    def test_unmatched_title_queues_for_review_and_manual_remap_connects_to_existing(
        self,
        mock_played,
        mock_search,
    ):
        mock_search.return_value = {"results": []}
        mock_played.return_value = [
            self._entry(
                "01008d300c50c000",
                "Super Nintendo Entertainment System \u2013 Nintendo Classics",
                40,
            ),
            self._entry("0400486024dec000", "Ocarina Remaster Rebrand", 612, "BEE"),
        ]

        _counts, warnings = nintendo.importer(None, self.user, "new")
        self.assertIn("0400486024dec000", warnings)
        ref = ExternalReference.objects.get(
            user=self.user,
            integration="nintendo",
            external_identity="0400486024dec000",
        )
        self.assertEqual(ref.review_status, ExternalReferenceReviewStatus.NEEDS_REVIEW.value)

        # Pin the rebranded title to an existing IGDB game and ignore the NSO app.
        oot = Item.objects.create(
            media_id="1029",
            source=Sources.IGDB.value,
            media_type=MediaTypes.GAME.value,
            title="The Legend of Zelda: Ocarina of Time",
            image="",
        )
        Game.objects.create(
            item=oot,
            user=self.user,
            status=Status.IN_PROGRESS.value,
            progress=500,
        )
        ref.corrected_item = oot
        ref.review_status = ExternalReferenceReviewStatus.CORRECTED.value
        ref.save(update_fields=["corrected_item", "review_status"])

        ExternalReference.objects.filter(
            user=self.user,
            integration="nintendo",
            external_identity="01008d300c50c000",
        ).update(review_status=ExternalReferenceReviewStatus.IGNORED.value)

        mock_search.reset_mock()
        counts, warnings = nintendo.importer(None, self.user, "new")
        self.assertEqual(warnings, "")
        self.assertEqual(counts["baseline"], 1)
        mock_search.assert_not_called()

    @patch("integrations.imports.nintendo.services.search")
    @patch("integrations.imports.nintendo.nintendo_api.get_played_games")
    def test_deleted_game_is_not_recreated_and_new_only_baselines(
        self,
        mock_played,
        mock_search,
    ):
        self.account.import_existing_playtime = False
        self.account.save(update_fields=["import_existing_playtime"])

        DeletedMedia.objects.create(
            user=self.user,
            media_id="5001",
            source=Sources.IGDB.value,
            media_type=MediaTypes.GAME.value,
        )
        mock_played.return_value = [
            self._entry("01001", "Deleted Game", 300),
            self._entry("01002", "Backlog Game", 240),
        ]
        mock_search.side_effect = [
            {"results": [{"media_id": "5001", "title": "Deleted Game", "image": ""}]},
            {"results": [{"media_id": "5002", "title": "Backlog Game", "image": ""}]},
        ]

        counts, _warnings = nintendo.importer(None, self.user, "new")
        self.assertEqual(counts["created"], 0)
        self.assertEqual(counts["baseline"], 1)
        self.assertEqual(Game.objects.filter(user=self.user).count(), 0)


class NintendoViewTests(TestCase):
    """Connect, authorize, sync, disconnect, and provider detail page tests."""

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="nintendo_user",
            password="pw",
        )
        self.client.force_login(self.user)

    def test_connection_tab_renders_inline_login_and_form(self):
        response = self.client.get(
            reverse("provider_detail", args=["nintendo"]) + "?tab=connection",
        )
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn(reverse("nintendo_auth_start"), html)
        self.assertIn(reverse("nintendo_connect"), html)
        self.assertNotIn("activeModal === 'nintendo'", html)

    def test_auth_start_sets_pkce_verifier_in_session_and_redirects(self):
        response = self.client.get(reverse("nintendo_auth_start"))
        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            response["Location"].startswith(
                "https://accounts.nintendo.com/connect/1.0.0/authorize?",
            ),
        )
        self.assertTrue(self.client.session.get("nintendo_pkce_verifier"))

    @patch("integrations.views.tasks.import_nintendo.delay")
    @patch(
        "integrations.views.nintendo_api.get_account",
        return_value=("acct-1", "Mario"),
    )
    @patch(
        "integrations.views.nintendo_api.exchange_session_token",
        return_value="session-token-1",
    )
    def test_connect_sync_and_disconnect_lifecycle(
        self,
        mock_exchange,
        _mock_account,
        mock_delay,
    ):
        self.client.get(reverse("nintendo_auth_start"))
        verifier = self.client.session["nintendo_pkce_verifier"]

        next_url = reverse("provider_detail", args=["nintendo"]) + "?tab=connection"
        response = self.client.post(
            reverse("nintendo_connect"),
            {
                "callback_url": "npf5c38e31cd085304b://auth#session_token_code=code-1",
                "existing_playtime": "new_only",
                "next": next_url,
            },
        )
        self.assertRedirects(response, next_url)
        mock_exchange.assert_called_once_with(
            "npf5c38e31cd085304b://auth#session_token_code=code-1",
            verifier,
        )
        account = NintendoAccount.objects.get(user=self.user)
        self.assertEqual(account.account_id, "acct-1")
        self.assertEqual(account.nickname, "Mario")
        self.assertFalse(account.import_existing_playtime)
        self.assertIsNone(self.client.session.get("nintendo_pkce_verifier"))
        mock_delay.assert_called_once_with(user_id=self.user.id, mode="new")
        task = PeriodicTask.objects.get(task=NINTENDO_RECURRING_TASK_NAME)
        self.assertEqual(task.crontab.hour, f"*/{nintendo.SYNC_EVERY_HOURS}")

        PlaytimeSnapshot.objects.create(
            user=self.user,
            source="nintendo",
            media_id="1029",
            minutes=600,
            seen_at=timezone.now(),
        )
        self.client.post(reverse("import_nintendo"), {"existing_playtime": "import"})
        account.refresh_from_db()
        self.assertTrue(account.import_existing_playtime)
        self.assertEqual(mock_delay.call_count, 2)

        self.client.post(reverse("nintendo_disconnect"))
        self.assertFalse(NintendoAccount.objects.filter(user=self.user).exists())
        self.assertFalse(
            PlaytimeSnapshot.objects.filter(user=self.user, source="nintendo").exists(),
        )
        self.assertFalse(
            PeriodicTask.objects.filter(task=NINTENDO_RECURRING_TASK_NAME).exists(),
        )

    @patch("integrations.views.services.search")
    def test_match_reference_map_redirects_to_nintendo_activity(self, mock_search):
        reference = ExternalReference.objects.create(
            user=self.user,
            integration="nintendo",
            source_account="acct-1",
            external_namespace="nintendo_title_id",
            external_identity="0400f65024266000",
            media_type=MediaTypes.GAME.value,
            review_status=ExternalReferenceReviewStatus.NEEDS_REVIEW.value,
            metadata={"title": "Yakuza Kiwami"},
        )
        mock_search.return_value = {
            "results": [{"media_id": "19560", "title": "Yakuza Kiwami", "image": ""}],
        }
        response = self.client.post(
            reverse("match_reference_map", args=[reference.pk]),
            {"q": "Yakuza Kiwami", "destination_media_id": "19560"},
        )
        self.assertRedirects(
            response,
            reverse("provider_detail", args=["nintendo"]) + "?tab=activity",
        )
