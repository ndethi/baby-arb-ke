"""TikTok drafts: upload the listing video to the creator's TikTok inbox.

Content Posting API, "upload to inbox" (scope video.upload): the video lands as
a draft and TikTok notifies the creator, who adds a sound, pastes the caption
and posts it. Nothing is ever posted publicly from here.

- Login: TikTok Login Kit (web). The redirect is a static HTTPS page on GitHub
  Pages that shows the code; `baby-arb mkt tiktok-login --url ...` exchanges it.
- Tokens: access tokens last 2 h, refresh tokens 180 days and rotate on every
  refresh, so they live in a local token file (gitignored, mode 600), not .env.
- Limits: at most DAILY_DRAFTS pending uploads per 24 h; extras wait (tick.py).
- TikTok's guidelines rule out logos or promotional text on content shared
  through the API: the upload is the clean video (pipeline.tiktok_video_for).

Only this module may call TikTok's API (tests/test_marketing_guardrails.py).
"""

from __future__ import annotations

import json
import os
import secrets
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

import httpx
import structlog

log = structlog.get_logger(__name__)

AUTH_URL = "https://www.tiktok.com/v2/auth/authorize/"
API = "https://open.tiktokapis.com/v2"
TOKEN_URL = f"{API}/oauth/token/"
INBOX_INIT_URL = f"{API}/post/publish/inbox/video/init/"
STATUS_URL = f"{API}/post/publish/status/fetch/"
SCOPES = "user.info.basic,video.upload"
TIKTOK_VIDEO = "tiktok_video"  # Render.asset of the clean upload video
DAILY_DRAFTS = 5  # TikTok: at most 5 pending shares in any 24 hours
MB = 1024 * 1024
MAX_SINGLE = 64 * MB  # a file up to this size goes up in one piece
CHUNK = 10 * MB  # chunk size above that (TikTok: 5-64 MB, last chunk up to 128 MB)
REFRESH_MARGIN = timedelta(minutes=5)
TIMEOUT = 120.0


class TikTokError(RuntimeError):
    """A TikTok call failed (or there is no usable login)."""


def chunking(size: int) -> tuple[int, int]:
    """(chunk_size, total_chunk_count) for a file of `size` bytes."""
    if size <= 0:
        raise TikTokError("empty video")
    if size <= MAX_SINGLE:
        return size, 1
    return CHUNK, size // CHUNK  # the remainder rides on the last chunk


def _utcnow() -> datetime:
    return datetime.now(UTC)


class TokenStore:
    """The token file: JSON, readable by this user only."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> dict[str, Any] | None:
        """The saved token, or None when there is no login yet."""
        try:
            data: dict[str, Any] = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data

    def save(self, data: dict[str, Any]) -> None:
        """Write atomically with mode 600."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        tmp.replace(self.path)

    @property
    def state_path(self) -> Path:
        """Where the pending login's anti-CSRF state is kept."""
        return self.path.with_name(self.path.stem + ".state")


class TikTokClient:
    """Login, token refresh and inbox uploads for one TikTok account."""

    def __init__(self, client_key: str, client_secret: str, redirect_uri: str,
                 store: TokenStore, client: httpx.Client | None = None,
                 clock: Callable[[], datetime] = _utcnow) -> None:
        self.client_key = client_key
        self.client_secret = client_secret
        self.redirect_uri = redirect_uri
        self.store = store
        self.http = client or httpx.Client(timeout=TIMEOUT)
        self.clock = clock

    # ------------------------------------------------------------------ login

    def start_login(self) -> str:
        """The URL to open in a browser; remembers its state for finish_login."""
        state = secrets.token_urlsafe(16)
        self.store.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.store.state_path.write_text(state, encoding="utf-8")
        return AUTH_URL + "?" + urlencode({
            "client_key": self.client_key, "scope": SCOPES, "response_type": "code",
            "redirect_uri": self.redirect_uri, "state": state})

    def finish_login(self, callback_url: str) -> dict[str, Any]:
        """Exchange the code in the URL the callback page shows; saves the token.

        Raises:
            TikTokError: TikTok refused, the state doesn't match, or no code.
        """
        query = parse_qs(urlparse(callback_url.strip()).query)
        if "error" in query:
            raise TikTokError(f"TikTok login refused: {query.get('error_description', query['error'])[0]}")
        code, state = query.get("code", [""])[0], query.get("state", [""])[0]
        if not code:
            raise TikTokError("no code in that URL")
        try:
            expected = self.store.state_path.read_text(encoding="utf-8").strip()
        except OSError:
            raise TikTokError("no login in progress: run tiktok-login first") from None
        if not secrets.compare_digest(state, expected):
            raise TikTokError("state doesn't match this login: start again")
        token = self._token_request({"code": code, "grant_type": "authorization_code",
                                     "redirect_uri": self.redirect_uri})
        self.store.state_path.unlink(missing_ok=True)
        return token

    def _token_request(self, form: dict[str, str]) -> dict[str, Any]:
        try:
            resp = self.http.post(TOKEN_URL, data={"client_key": self.client_key,
                                                   "client_secret": self.client_secret, **form})
            body = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise TikTokError(f"token request failed: {type(exc).__name__}") from None
        if resp.status_code != 200 or body.get("error") or not body.get("access_token"):
            raise TikTokError(f"token request refused: {body.get('error_description') or body.get('error') or resp.status_code}")
        now = self.clock()
        token = {
            "access_token": body["access_token"],
            "expires_at": (now + timedelta(seconds=int(body.get("expires_in", 0)))).isoformat(),
            "refresh_token": body.get("refresh_token"),
            "refresh_expires_at": (now + timedelta(
                seconds=int(body.get("refresh_expires_in", 0)))).isoformat(),
            "open_id": body.get("open_id"),
            "scope": body.get("scope"),
        }
        self.store.save(token)
        return token

    def access_token(self) -> str:
        """A valid access token, refreshing (and saving the rotated refresh token) if due.

        Raises:
            TikTokError: no login, or the refresh token has expired.
        """
        token = self.store.load()
        if not token:
            raise TikTokError("not logged in to TikTok: run `baby-arb mkt tiktok-login`")
        now = self.clock()
        if datetime.fromisoformat(token["expires_at"]) - REFRESH_MARGIN > now:
            return str(token["access_token"])
        if not token.get("refresh_token") or datetime.fromisoformat(
                token["refresh_expires_at"]) <= now:
            raise TikTokError("TikTok login expired: run `baby-arb mkt tiktok-login`")
        return str(self._token_request({"grant_type": "refresh_token",
                                        "refresh_token": token["refresh_token"]})["access_token"])

    # ------------------------------------------------------------------ uploads

    def _api(self, url: str, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            resp = self.http.post(url, json=payload, headers={
                "Authorization": f"Bearer {self.access_token()}",
                "Content-Type": "application/json; charset=UTF-8"})
            body: dict[str, Any] = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise TikTokError(f"TikTok call failed: {type(exc).__name__}") from None
        error = body.get("error") or {}
        if resp.status_code != 200 or error.get("code", "ok") != "ok":
            raise TikTokError(f"TikTok refused: {error.get('code') or resp.status_code}"
                              + (f" ({error['message']})" if error.get("message") else ""))
        data: dict[str, Any] = body.get("data") or {}
        return data

    def upload_draft(self, video: Path) -> str:
        """Send the MP4 to the creator's TikTok inbox; returns TikTok's publish_id.

        Raises:
            TikTokError: any step failed (nothing reaches the inbox then).
        """
        try:
            payload = video.read_bytes()
        except OSError as exc:
            raise TikTokError(f"can't read the video: {exc}") from None
        size = len(payload)
        chunk, count = chunking(size)
        data = self._api(INBOX_INIT_URL, {"source_info": {
            "source": "FILE_UPLOAD", "video_size": size, "chunk_size": chunk,
            "total_chunk_count": count}})
        upload_url, publish_id = data.get("upload_url"), data.get("publish_id")
        if not upload_url or not publish_id:
            raise TikTokError("TikTok gave no upload address")
        for i in range(count):
            first = i * chunk
            last = size - 1 if i == count - 1 else first + chunk - 1
            try:
                resp = self.http.put(upload_url, content=payload[first:last + 1], headers={
                    "Content-Type": "video/mp4",
                    "Content-Range": f"bytes {first}-{last}/{size}"})
            except httpx.HTTPError as exc:
                raise TikTokError(f"upload failed: {type(exc).__name__}") from None
            if resp.status_code not in (200, 201, 206):
                raise TikTokError(f"upload refused: HTTP {resp.status_code}")
        log.info("tiktok_draft_uploaded", publish_id=publish_id, bytes=size)
        return str(publish_id)

    def status(self, publish_id: str) -> str:
        """TikTok's processing status for an upload (e.g. SEND_TO_USER_INBOX)."""
        return str(self._api(STATUS_URL, {"publish_id": publish_id}).get("status") or "UNKNOWN")


def make_tiktok(settings: Any) -> TikTokClient | None:
    """A client when TikTok drafts are switched on and the app keys are set, else None."""
    if not getattr(settings, "tiktok_drafts_enabled", False):
        return None
    key, secret, redirect = (settings.tiktok_client_key, settings.tiktok_client_secret,
                             settings.tiktok_redirect_uri)
    if not (key and secret and redirect):
        log.warning("tiktok_drafts_enabled_but_not_configured")
        return None
    return TikTokClient(key, secret, redirect, TokenStore(Path(settings.tiktok_token_file)))
