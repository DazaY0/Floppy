"""Nintendo Store / My Nintendo (com.nintendo.znej) API client for Switch play history.

Nintendo has no public playtime API. The Nintendo Store mobile app
(``com.nintendo.znej``) uses standard Nintendo Account OAuth2 + PKCE without
Parental Controls or an external ``f``-token server:

- ``accounts.nintendo.com/connect/1.0.0/authorize`` -> user signs in and copies
  the ``npf5c38e31cd085304b://auth#session_token_code=...`` link
- ``accounts.nintendo.com/connect/1.0.0/api/session_token`` -> long-lived
  ``session_token`` (valid up to ~2 years)
- ``accounts.nintendo.com/connect/1.0.0/api/token`` -> short-lived Bearer
  ``access_token`` + ``id_token``
- ``api.accounts.nintendo.com/2.0.0/users/me`` -> account ID & nickname
- ``app-api.znej.nintendo.com/api/v2.0/users/me/play_histories`` -> full Switch
  (``HAC``) and Switch 2 (``BEE``) play history with minute-level lifetime
  totals and first/last played timestamps.
"""

import base64
import hashlib
import json
import logging
import os
from urllib.parse import parse_qs, quote, urlencode, urlparse

import requests
from django.utils.dateparse import parse_datetime

from app.log_safety import exception_summary
from integrations.imports.helpers import ConnectionAuthError, MediaImportError

logger = logging.getLogger(__name__)

PROVIDER = "Nintendo"
CLIENT_ID = "5c38e31cd085304b"
REDIRECT_URI = f"npf{CLIENT_ID}://auth"
AUTHORIZE_URL = "https://accounts.nintendo.com/connect/1.0.0/authorize"
SESSION_TOKEN_URL = "https://accounts.nintendo.com/connect/1.0.0/api/session_token"  # noqa: S105
ACCESS_TOKEN_URL = "https://accounts.nintendo.com/connect/1.0.0/api/token"  # noqa: S105
ACCOUNT_ME_URL = "https://api.accounts.nintendo.com/2.0.0/users/me"
PLAY_HISTORIES_URL = "https://app-api.znej.nintendo.com/api/v2.0/users/me/play_histories"
SCOPE = "openid user user.mii user.email user.links[].id"
USER_AGENT = "com.nintendo.znej/1.0.0 (Android)"
REQUEST_TIMEOUT_SECONDS = 30
HTTP_BAD_REQUEST = 400
AUTH_REJECT_STATUSES = frozenset({401, 403})
RATE_LIMIT_STATUS = 429
SERVER_ERROR_MIN = 500
JWT_MIN_PARTS = 2


def _b64url(data):
    """Return unpadded base64url text for PKCE parameters."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def build_authorize_url():
    """Return ``(authorize_url, code_verifier)`` for Nintendo OAuth2 PKCE."""
    state = _b64url(os.urandom(36))
    code_verifier = _b64url(os.urandom(32))
    challenge = _b64url(hashlib.sha256(code_verifier.encode("ascii")).digest())
    params = urlencode(
        {
            "state": state,
            "redirect_uri": REDIRECT_URI,
            "client_id": CLIENT_ID,
            "scope": SCOPE,
            "response_type": "session_token_code",
            "session_token_code_challenge": challenge,
            "session_token_code_challenge_method": "S256",
            "theme": "login_form",
        },
        quote_via=quote,
    )
    return f"{AUTHORIZE_URL}?{params}", code_verifier


def extract_session_token_code(callback_url):
    """Extract ``session_token_code`` from the copied Nintendo redirect URL."""
    raw = (callback_url or "").strip()
    if not raw:
        msg = "Paste the copied Nintendo login link before connecting."
        raise MediaImportError(msg)

    parsed = urlparse(raw)
    for source in (parsed.fragment, parsed.query):
        codes = parse_qs(source).get("session_token_code")
        if codes and codes[0].strip():
            return codes[0].strip()

    msg = (
        "Could not find session_token_code in that link. Right-click "
        "'Select this person' on Nintendo's login page and choose Copy Link Address."
    )
    raise MediaImportError(msg)


def _request_json(method, url, *, operation, auth_on_400=False, **kwargs):
    """Execute one Nintendo HTTP request and translate failures cleanly."""
    timeout = kwargs.pop("timeout", REQUEST_TIMEOUT_SECONDS)
    try:
        response = requests.request(method, url, timeout=timeout, **kwargs)
    except requests.RequestException as error:
        logger.warning(
            "Nintendo %s could not be completed: %s",
            operation,
            exception_summary(error),
        )
        msg = "Could not reach Nintendo. Check your connection and try again later."
        raise MediaImportError(msg) from error

    status = response.status_code
    if status in AUTH_REJECT_STATUSES or (auth_on_400 and status == HTTP_BAD_REQUEST):
        logger.warning("Nintendo %s rejected credentials (HTTP %s)", operation, status)
        msg = (
            "Nintendo rejected or expired your session token. "
            "Reconnect your Nintendo account."
        )
        raise ConnectionAuthError(msg)
    if status == RATE_LIMIT_STATUS:
        logger.warning("Nintendo %s rate limited (HTTP 429)", operation)
        msg = "Nintendo rate limit exceeded. Please try again later."
        raise MediaImportError(msg)
    if status >= SERVER_ERROR_MIN:
        logger.warning("Nintendo %s failed with HTTP %s", operation, status)
        msg = "Nintendo is currently unavailable. Please try again later."
        raise MediaImportError(msg)
    if status >= HTTP_BAD_REQUEST:
        logger.warning("Nintendo %s failed with HTTP %s", operation, status)
        msg = f"Nintendo request failed (HTTP {status})."
        raise MediaImportError(msg)

    try:
        return response.json()
    except ValueError as error:
        logger.warning("Nintendo %s returned invalid JSON", operation)
        msg = "Nintendo returned an unexpected response. Try again later."
        raise MediaImportError(msg) from error


def exchange_session_token(callback_url, code_verifier):
    """Exchange a copied callback URL and PKCE verifier for a ``session_token``."""
    if not code_verifier:
        msg = (
            "Start Nintendo login from this page first, then paste the copied "
            "'Select this person' link."
        )
        raise MediaImportError(msg)

    code = extract_session_token_code(callback_url)
    payload = _request_json(
        "POST",
        SESSION_TOKEN_URL,
        operation="session token exchange",
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        },
        data={
            "client_id": CLIENT_ID,
            "session_token_code": code,
            "session_token_code_verifier": code_verifier,
        },
    )
    session_token = str(payload.get("session_token") or "").strip()
    if not session_token:
        msg = "Nintendo did not return a session token. Start login again and retry."
        raise MediaImportError(msg)
    return session_token


def get_access_token(session_token):
    """Exchange a saved ``session_token`` for ``(access_token, id_token)``."""
    payload = _request_json(
        "POST",
        ACCESS_TOKEN_URL,
        operation="access token refresh",
        auth_on_400=True,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        },
        json={
            "client_id": CLIENT_ID,
            "session_token": session_token,
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer-session-token",
        },
    )
    access_token = str(payload.get("access_token") or "").strip()
    if not access_token:
        msg = "Nintendo did not return an access token. Reconnect your Nintendo account."
        raise ConnectionAuthError(msg)
    return access_token, str(payload.get("id_token") or "").strip()


def _jwt_subject(id_token):
    """Extract the ``sub`` claim from a JWT without logging its contents."""
    parts = (id_token or "").split(".")
    if len(parts) < JWT_MIN_PARTS:
        return ""
    segment = parts[1]
    padded = segment + "=" * (-len(segment) % 4)
    try:
        decoded = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return ""
    return str(decoded.get("sub") or "").strip()


def get_account(session_token):
    """Return ``(account_id, nickname)`` for the owner of ``session_token``."""
    access_token, id_token = get_access_token(session_token)
    try:
        profile = _request_json(
            "GET",
            ACCOUNT_ME_URL,
            operation="account lookup",
            headers={
                "Authorization": f"Bearer {access_token}",
                "Accept": "application/json",
                "User-Agent": USER_AGENT,
            },
        )
    except MediaImportError:
        subject = _jwt_subject(id_token)
        if subject:
            return subject, ""
        raise

    account_id = str(profile.get("id") or _jwt_subject(id_token) or "").strip()
    nickname = str(profile.get("nickname") or "").strip()
    if not account_id:
        msg = "Could not determine Nintendo account ID. Reconnect and try again."
        raise MediaImportError(msg)
    return account_id, nickname


def get_played_games(session_token):
    """Return played Switch / Switch 2 titles from Nintendo's ``play_histories``."""
    access_token, _id_token = get_access_token(session_token)
    payload = _request_json(
        "GET",
        PLAY_HISTORIES_URL,
        operation="play history fetch",
        headers={
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
            "gentry-locale": "en-US",
        },
    )
    rows = payload.get("playHistories")
    if not isinstance(rows, list):
        rows = []

    games = []
    for entry in rows:
        if not isinstance(entry, dict):
            continue
        title_id = str(entry.get("titleId") or "").strip()
        if not title_id:
            continue
        raw_minutes = entry.get("totalPlayedMinutes")
        try:
            minutes = max(0, int(raw_minutes)) if raw_minutes is not None else 0
        except (TypeError, ValueError):
            minutes = 0
        games.append(
            {
                "title_id": title_id,
                "name": str(entry.get("titleName") or "").strip(),
                "platform": str(entry.get("platform") or "").strip(),
                "image_url": str(entry.get("imageUrl") or "").strip(),
                "minutes": minutes,
                "first_played": parse_datetime(str(entry.get("firstPlayedAt") or ""))
                if entry.get("firstPlayedAt")
                else None,
                "last_played": parse_datetime(str(entry.get("lastPlayedAt") or ""))
                if entry.get("lastPlayedAt")
                else None,
            },
        )

    logger.info("Found %d played Nintendo titles", len(games))
    return games
