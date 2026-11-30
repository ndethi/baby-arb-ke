"""TikTok inbox drafts: login, token rotation, chunked upload, and the 5-a-day queue."""

from __future__ import annotations

import json
import stat
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import respx
from baby_arb.marketing import tiktok as tt
from baby_arb.marketing.tick import tick
from baby_arb.posting.tables import Listing, Publication
from sqlmodel import Session, select

from tests.test_marketing_pipeline import CFG
from tests.test_marketing_publish import _approved
from tests.test_marketing_reel import ReelMeta, VideoNotifier, stub_reel  # noqa: F401
from tests.test_marketing_tick import OPS, THU_SLOT, WED

NOW = datetime(2026, 12, 3, 16, 0, tzinfo=UTC)
REDIRECT = "https://example.github.io/site/tiktok-callback.html"


def _client(tmp_path, now=NOW):
    store = tt.TokenStore(tmp_path / "tok" / "tiktok_token.json")
    return tt.TikTokClient("ck", "cs", REDIRECT, store, client=httpx.Client(),
                           clock=lambda: now)


def _token_body(access="at1", refresh="rt1"):
    return {"access_token": access, "expires_in": 7200, "refresh_token": refresh,
            "refresh_expires_in": 15552000, "open_id": "oid", "scope": "user.info.basic,video.upload"}


def _save(client, expires_in=7200, refresh_in=86400):
    client.store.save({"access_token": "at0", "refresh_token": "rt0", "open_id": "oid",
                       "expires_at": (NOW + timedelta(seconds=expires_in)).isoformat(),
                       "refresh_expires_at": (NOW + timedelta(seconds=refresh_in)).isoformat()})


@pytest.mark.parametrize(("size", "expected"), [
    (2 * tt.MB, (2 * tt.MB, 1)),
    (tt.MAX_SINGLE, (tt.MAX_SINGLE, 1)),
    (100 * tt.MB + 5, (tt.CHUNK, 10)),
])
def test_chunking_follows_tiktok_rules(size, expected):
    chunk, count = tt.chunking(size)
    assert (chunk, count) == expected
    last = size - chunk * (count - 1)
    assert last <= 128 * tt.MB and (count == 1 or 5 * tt.MB <= chunk <= 64 * tt.MB)


@respx.mock
def test_login_checks_state_and_saves_token_privately(tmp_path):
    client = _client(tmp_path)
    url = client.start_login()
    q = parse_qs(urlparse(url).query)
    assert q["scope"] == ["user.info.basic,video.upload"] and q["redirect_uri"] == [REDIRECT]
    with pytest.raises(tt.TikTokError, match="state"):
        client.finish_login(f"{REDIRECT}?code=abc&state=wrong")
    route = respx.post(tt.TOKEN_URL).mock(return_value=httpx.Response(200, json=_token_body()))
    token = client.finish_login(f"{REDIRECT}?code=a%2Ab&state={q['state'][0]}")
    form = parse_qs(route.calls.last.request.content.decode())
    assert form["code"] == ["a*b"] and form["grant_type"] == ["authorization_code"]
    assert token["access_token"] == "at1"
    assert stat.S_IMODE(client.store.path.stat().st_mode) == 0o600
    assert not client.store.state_path.exists()


def test_login_refused_and_missing_code(tmp_path):
    client = _client(tmp_path)
    client.start_login()
    with pytest.raises(tt.TikTokError, match="refused"):
        client.finish_login(f"{REDIRECT}?error=access_denied&error_description=user+cancelled")
    with pytest.raises(tt.TikTokError, match="no code"):
        client.finish_login(REDIRECT)


@respx.mock
def test_expired_access_token_is_refreshed_and_refresh_token_rotated(tmp_path):
    client = _client(tmp_path)
    _save(client, expires_in=60)  # inside the 5-minute margin
    route = respx.post(tt.TOKEN_URL).mock(return_value=httpx.Response(
        200, json=_token_body("at2", "rt2")))
    assert client.access_token() == "at2"
    assert parse_qs(route.calls.last.request.content.decode())["refresh_token"] == ["rt0"]
    assert json.loads(client.store.path.read_text())["refresh_token"] == "rt2"
    assert client.access_token() == "at2" and route.call_count == 1  # now fresh


def test_no_login_or_expired_refresh_says_log_in(tmp_path):
    client = _client(tmp_path)
    with pytest.raises(tt.TikTokError, match="tiktok-login"):
        client.access_token()
    _save(client, expires_in=-10, refresh_in=-10)
    with pytest.raises(tt.TikTokError, match="expired"):
        client.access_token()


@respx.mock
def test_upload_draft_inits_then_puts_the_bytes(tmp_path):
    client = _client(tmp_path)
    _save(client)
    video = tmp_path / "tiktok.mp4"
    video.write_bytes(b"x" * 1000)
    init = respx.post(tt.INBOX_INIT_URL).mock(return_value=httpx.Response(200, json={
        "data": {"publish_id": "v_inbox_1", "upload_url": "https://up.tiktok.test/u?k=1"},
        "error": {"code": "ok", "message": ""}}))
    put = respx.put("https://up.tiktok.test/u?k=1").mock(return_value=httpx.Response(201))
    assert client.upload_draft(video) == "v_inbox_1"
    body = json.loads(init.calls.last.request.content)
    assert body == {"source_info": {"source": "FILE_UPLOAD", "video_size": 1000,
                                    "chunk_size": 1000, "total_chunk_count": 1}}
    assert init.calls.last.request.headers["Authorization"] == "Bearer at0"
    req = put.calls.last.request
    assert req.headers["Content-Range"] == "bytes 0-999/1000" and len(req.content) == 1000


@respx.mock
def test_upload_refusal_raises(tmp_path):
    client = _client(tmp_path)
    _save(client)
    video = tmp_path / "tiktok.mp4"
    video.write_bytes(b"x" * 10)
    respx.post(tt.INBOX_INIT_URL).mock(return_value=httpx.Response(403, json={
        "data": {}, "error": {"code": "spam_risk_too_many_pending_share", "message": "cap"}}))
    with pytest.raises(tt.TikTokError, match="spam_risk_too_many_pending_share"):
        client.upload_draft(video)


def test_make_tiktok_needs_switch_and_keys():
    from types import SimpleNamespace

    base = {"tiktok_client_key": "k", "tiktok_client_secret": "s", "tiktok_redirect_uri": REDIRECT,
            "tiktok_token_file": "data/cache/t.json"}
    assert tt.make_tiktok(SimpleNamespace(**base, tiktok_drafts_enabled=False)) is None
    assert tt.make_tiktok(SimpleNamespace(**{**base, "tiktok_client_key": None},
                                          tiktok_drafts_enabled=True)) is None
    assert isinstance(tt.make_tiktok(SimpleNamespace(**base, tiktok_drafts_enabled=True)),
                      tt.TikTokClient)


# --------------------------------------------------------------------------- the queue

class FakeTikTok:
    def __init__(self, fail=False):
        self.uploads: list[str] = []
        self.fail = fail

    def upload_draft(self, video):
        assert video.name == "tiktok.mp4" and video.is_file()
        if self.fail:
            raise tt.TikTokError("TikTok refused: spam_risk_user_banned_from_posting")
        self.uploads.append(video.parent.parent.name)
        return f"pid{len(self.uploads)}"


def _drafts(s):
    return s.exec(select(Publication).where(Publication.platform == "tiktok")
                  .order_by(Publication.id)).all()


def test_drafts_go_to_inbox_five_a_day_and_extras_wait(db_engine, tmp_path, stub_reel):  # noqa: F811
    with Session(db_engine) as s:
        codes = [_approved(s, tmp_path, WED, title=f"Graco stroller {i}") for i in range(6)]
        note, fake = VideoNotifier(), FakeTikTok()
        at = THU_SLOT + timedelta(minutes=1)
        tick(s, CFG, note, OPS, at, meta=ReelMeta(), assets_dir=tmp_path / "a",
             reels=True, tiktok=fake)
        assert all(s.get(Listing, c).status == "LIVE" for c in codes)
        assert fake.uploads == codes[:5]
        assert [d.status for d in _drafts(s)] == ["LIVE"] * 5 + ["WAITING"]
        texts = [t for k, t in note.sent if k == "text"]
        assert sum("TikTok draft is in your TikTok inbox" in t for t in texts) == 5
        assert any("⏳" in t and codes[5] in t for t in texts)
        assert ("video", "tiktok.mp4") not in note.sent  # nothing to post by hand

        tick(s, CFG, note, OPS, at + timedelta(hours=23), tiktok=fake, assets_dir=tmp_path / "a")
        assert fake.uploads == codes[:5]  # still inside the 24 hours
        tick(s, CFG, note, OPS, at + timedelta(hours=24, minutes=5), tiktok=fake,
             assets_dir=tmp_path / "a")
        assert fake.uploads == codes  # the sixth went a day later
        assert [d.status for d in _drafts(s)] == ["LIVE"] * 6


def test_failed_draft_sends_video_to_post_by_hand(db_engine, tmp_path, stub_reel):  # noqa: F811
    with Session(db_engine) as s:
        code = _approved(s, tmp_path, WED)
        note = VideoNotifier()
        tick(s, CFG, note, OPS, THU_SLOT + timedelta(minutes=1), meta=ReelMeta(),
             assets_dir=tmp_path / "a", reels=True, tiktok=FakeTikTok(fail=True))
        assert s.get(Listing, code).status == "LIVE"
        (draft,) = _drafts(s)
        assert draft.status == "FAILED" and "banned" in draft.error
        assert ("video", "tiktok.mp4") in note.sent
        assert any("TikTok draft didn't go" in t for k, t in note.sent if k == "text")


def test_send_draft_now_uploads_records_and_respects_the_cap(db_engine, tmp_path, stub_reel):  # noqa: F811
    from baby_arb.marketing.tick import send_draft_now

    with Session(db_engine) as s:
        code = _approved(s, tmp_path, WED)
        fake = FakeTikTok()
        assert send_draft_now(s, code.lower(), fake, tmp_path / "a", NOW) == "pid1"
        (draft,) = _drafts(s)
        assert (draft.status, draft.kind, draft.post_id) == ("LIVE", "draft", "pid1")
        for _ in range(4):
            send_draft_now(s, code, fake, tmp_path / "a", NOW)
        with pytest.raises(tt.TikTokError, match="5 TikTok drafts"):
            send_draft_now(s, code, fake, tmp_path / "a", NOW + timedelta(hours=23))
        assert send_draft_now(s, code, fake, tmp_path / "a", NOW + timedelta(hours=25)) == "pid6"
        with pytest.raises(tt.TikTokError, match="no listing"):
            send_draft_now(s, "P-9999", fake, tmp_path / "a", NOW)
