"""Phase 3 publishing: Graph client (mocked), images, records, and the tick path."""

from __future__ import annotations

import io
from datetime import timedelta
from types import SimpleNamespace

import httpx
import pytest
import respx
from baby_arb.marketing import pipeline as pl
from baby_arb.marketing.publish import (
    GRAPH,
    MetaClient,
    MetaError,
    make_meta,
    post_images,
    publish_listing,
)
from baby_arb.marketing.tick import tick
from baby_arb.posting.tables import Listing, Publication, ScheduleRow
from PIL import Image
from sqlmodel import Session, select

from tests.test_marketing_pipeline import CFG, model
from tests.test_marketing_pipeline import fake_renderer as _fake_renderer
from tests.test_marketing_tick import OPS, THU_SLOT, WED, FakeNotifier


def fake_renderer(view, photos, layout, out_dir):
    """Like the pipeline fake, with the real renderer's file names (feed_4x5.png...)."""
    result = _fake_renderer(view, photos, layout, out_dir)
    for name, real in (("feed", "feed_4x5"), ("story", "story_9x16")):
        path = result.paths[name].rename(out_dir / f"{real}.png")
        result.paths[name] = path
    return result

PAGE, IG = "111", "222"


def _jpeg(size=(1200, 1600)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, (180, 200, 220)).save(buf, "JPEG")
    return buf.getvalue()


def _page_token():
    respx.get(f"{GRAPH}/{PAGE}").mock(return_value=httpx.Response(
        200, json={"access_token": "pagetok", "id": PAGE}))


def _client(**kw):
    return MetaClient("tok", PAGE, IG, "secret", client=httpx.Client(), sleep=lambda s: None,
                      **kw)


# --------------------------------------------------------------------------- Graph client

@respx.mock
def test_hidden_photo_upload_returns_largest_cdn_url(tmp_path):
    _page_token()
    path = tmp_path / "a.jpg"
    path.write_bytes(_jpeg())
    up = respx.post(f"{GRAPH}/{PAGE}/photos").mock(
        return_value=httpx.Response(200, json={"id": "p1"}))
    respx.get(f"{GRAPH}/p1").mock(return_value=httpx.Response(200, json={"images": [
        {"width": 320, "source": "https://cdn/small.jpg"},
        {"width": 1080, "source": "https://cdn/big.jpg"}]}))
    assert _client().upload_hidden_photo(path) == ("p1", "https://cdn/big.jpg")
    body = up.calls[0].request.content
    assert b'name="published"\r\n\r\nfalse' in body and b'name="appsecret_proof"' in body
    assert b'name="access_token"\r\n\r\npagetok' in body  # posted as the Page itself


@respx.mock
def test_errors_carry_metas_message_not_the_token():
    _page_token()
    respx.post(f"{GRAPH}/{PAGE}/feed").mock(return_value=httpx.Response(
        400, json={"error": {"message": "(#200) Permissions error"}}))
    with pytest.raises(MetaError) as err:
        _client().facebook_post("hi", ["p1"])
    assert "Permissions error" in str(err.value) and "tok" not in str(err.value)


@respx.mock
def test_facebook_post_attaches_uploaded_photos():
    _page_token()
    feed = respx.post(f"{GRAPH}/{PAGE}/feed").mock(
        return_value=httpx.Response(200, json={"id": "111_9"}))
    respx.get(f"{GRAPH}/111_9").mock(return_value=httpx.Response(
        200, json={"permalink_url": "https://facebook.com/p/9"}))
    assert _client().facebook_post("caption", ["p1", "p2"]) == ("111_9",
                                                                "https://facebook.com/p/9")
    body = feed.calls[0].request.content.decode()
    assert "attached_media%5B1%5D=%7B%22media_fbid%22%3A%22p2%22%7D" in body


@respx.mock
def test_permalink_failure_never_reposts(db_engine, tmp_path):
    """The post exists once the create call returns; a failed link lookup must not
    make the retry publish it a second time."""
    _page_token()
    feed = respx.post(f"{GRAPH}/{PAGE}/feed").mock(
        return_value=httpx.Response(200, json={"id": "111_9"}))
    respx.get(f"{GRAPH}/111_9").mock(return_value=httpx.Response(
        500, json={"error": {"message": "temporarily unavailable"}}))
    from baby_arb.marketing.publish import _twice
    client = _client()
    assert _twice(lambda: client.facebook_post("caption", ["p1"])) == ("111_9", None)
    assert feed.call_count == 1


@respx.mock
def test_instagram_permalink_failure_keeps_the_media_id():
    respx.post(f"{GRAPH}/{IG}/media").mock(return_value=httpx.Response(200, json={"id": "c1"}))
    respx.get(f"{GRAPH}/c1").mock(return_value=httpx.Response(
        200, json={"status_code": "FINISHED"}))
    pub = respx.post(f"{GRAPH}/{IG}/media_publish").mock(
        return_value=httpx.Response(200, json={"id": "m1"}))
    respx.get(f"{GRAPH}/m1").mock(side_effect=httpx.ConnectError("down"))
    assert _client().instagram_post("cap", ["https://cdn/1"]) == ("m1", None)
    assert pub.call_count == 1


@respx.mock
def test_instagram_carousel_waits_then_publishes():
    made = iter(["c1", "c2", "car"])
    media = respx.post(f"{GRAPH}/{IG}/media").mock(
        side_effect=lambda req: httpx.Response(200, json={"id": next(made)}))
    states = iter(["IN_PROGRESS", "FINISHED"])
    respx.get(f"{GRAPH}/c1").mock(side_effect=lambda req: httpx.Response(
        200, json={"status_code": next(states)}))
    respx.get(f"{GRAPH}/c2").mock(return_value=httpx.Response(
        200, json={"status_code": "FINISHED"}))
    respx.get(f"{GRAPH}/car").mock(return_value=httpx.Response(
        200, json={"status_code": "FINISHED"}))
    pub = respx.post(f"{GRAPH}/{IG}/media_publish").mock(
        return_value=httpx.Response(200, json={"id": "m1"}))
    respx.get(f"{GRAPH}/m1").mock(return_value=httpx.Response(
        200, json={"permalink": "https://instagram.com/p/x"}))
    assert _client().instagram_post("cap", ["https://cdn/1", "https://cdn/2"]) == (
        "m1", "https://instagram.com/p/x")
    last = media.calls[-1].request.content.decode()
    assert "media_type=CAROUSEL" in last and "children=c1%2Cc2" in last
    assert "creation_id=car" in pub.calls[0].request.content.decode()


@respx.mock
def test_failed_container_raises():
    respx.post(f"{GRAPH}/{IG}/media").mock(return_value=httpx.Response(200, json={"id": "c"}))
    respx.get(f"{GRAPH}/c").mock(return_value=httpx.Response(200, json={"status_code": "ERROR"}))
    with pytest.raises(MetaError, match="ERROR"):
        _client().instagram_post("cap", ["https://cdn/1"])


def test_make_meta_needs_switch_and_values():
    on = SimpleNamespace(meta_publish_enabled=True, meta_system_user_token="t",
                         meta_page_id="1", meta_ig_user_id="2", meta_app_secret=None)
    assert isinstance(make_meta(on), MetaClient)
    assert make_meta(SimpleNamespace(**{**on.__dict__, "meta_publish_enabled": False})) is None
    assert make_meta(SimpleNamespace(**{**on.__dict__, "meta_ig_user_id": None})) is None


# --------------------------------------------------------------------------- publishing

class FakeMeta:
    def __init__(self, fail: dict[str, int] | None = None):
        self.calls: list[tuple[str, object]] = []
        self.fail = dict(fail or {})  # platform -> failures left

    def upload_hidden_photo(self, path):
        with Image.open(path) as im:
            assert im.size == (1080, 1350) and im.format == "JPEG"
        n = len([c for c in self.calls if c[0] == "upload"]) + 1
        self.calls.append(("upload", path.name))
        return f"p{n}", f"https://cdn/{n}.jpg"

    def _maybe_fail(self, platform):
        if self.fail.get(platform, 0) > 0:
            self.fail[platform] -= 1
            raise MetaError(f"{platform} down")

    def facebook_post(self, caption, photo_ids):
        self.calls.append(("facebook", list(photo_ids)))
        self._maybe_fail("facebook")
        return "fb1", "https://facebook.com/fb1"

    def instagram_post(self, caption, urls):
        self.calls.append(("instagram", list(urls)))
        self._maybe_fail("instagram")
        return "ig1", "https://instagram.com/p/ig1"


def _approved(session, tmp_path, now, line="2000 B", title="Graco Modes stroller"):
    ctx = pl.Context(session=session, cfg=CFG, assets_dir=tmp_path / "a", actor="111",
                     now=now, renderer=fake_renderer, completer=model())
    step = pl.intake(ctx, [_jpeg(), _jpeg((1600, 1200))], line)
    step = pl.answer(ctx, step.code, "title", title)
    pl.approve(ctx, step.code)
    return step.code


def test_post_images_are_feed_then_photos_in_admin_order(db_engine, tmp_path):
    with Session(db_engine) as s:
        code = _approved(s, tmp_path, WED)
        listing = s.get(Listing, code)
        listing.layout = listing.layout.replace('"photo_order": [1, 2]', '"photo_order": [2, 1]')
        paths = post_images(s, listing, tmp_path / "out")
        assert [p.name for p in paths] == ["00.jpg", "01.jpg", "02.jpg"]
        assert all(Image.open(p).size == (1080, 1350) for p in paths)


def test_publish_records_each_platform_and_never_double_posts(db_engine, tmp_path):
    with Session(db_engine) as s:
        code = _approved(s, tmp_path, WED)
        listing, meta = s.get(Listing, code), FakeMeta()
        row = s.exec(select(ScheduleRow)).one()
        result = publish_listing(s, meta, listing, row, tmp_path / "out")
        assert [p.platform for p in result.live] == ["facebook", "instagram"]
        assert ("facebook", ["p1", "p2", "p3"]) in meta.calls
        assert ("instagram", ["https://cdn/1.jpg", "https://cdn/2.jpg", "https://cdn/3.jpg"]) \
            in meta.calls
        assert publish_listing(s, meta, listing, row, tmp_path / "out").live == []
        assert len(s.exec(select(Publication)).all()) == 2


def test_one_retry_then_failed(db_engine, tmp_path):
    with Session(db_engine) as s:
        code = _approved(s, tmp_path, WED)
        meta = FakeMeta(fail={"instagram": 2, "facebook": 1})
        result = publish_listing(s, meta, s.get(Listing, code), None, tmp_path / "out")
        assert [p.platform for p in result.live] == ["facebook"]  # second try worked
        assert result.failed == {"instagram": "instagram down"}
        assert [c[0] for c in meta.calls].count("instagram") == 2  # retried once, no loop
        failed = s.exec(select(Publication).where(Publication.status == "FAILED")).one()
        assert failed.platform == "instagram" and failed.error == "instagram down"


# --------------------------------------------------------------------------- tick

@pytest.fixture
def no_digests(monkeypatch):
    monkeypatch.setattr("baby_arb.marketing.tick.DIGESTS", ())


def test_tick_publishes_due_slot_and_goes_live(db_engine, tmp_path, no_digests):
    with Session(db_engine) as s:
        code = _approved(s, tmp_path, WED)
        note, meta = FakeNotifier(), FakeMeta()
        at = THU_SLOT + timedelta(minutes=1)
        assert tick(s, CFG, note, OPS, at, meta=meta, assets_dir=tmp_path / "a") == [
            f"published {code}"]
        assert s.get(Listing, code).status == "LIVE"
        assert s.exec(select(ScheduleRow)).one().status == "POSTED"
        texts = [t for k, t in note.sent if k == "text"]
        assert "https://instagram.com/p/ig1" in texts[-1] and "is live" in texts[-1]
        albums = [t for k, t in note.sent if k == "album"]
        assert albums == [["story_9x16.png", "tiktok_1.png"]]  # manual leftovers only
        assert tick(s, CFG, note, OPS, at + timedelta(minutes=5), meta=meta) == []


def test_unexpected_publish_error_sends_files_now_not_two_hours_later(
        db_engine, tmp_path, no_digests, monkeypatch):
    def boom(*a, **kw):
        raise KeyError("photo 2")
    monkeypatch.setattr("baby_arb.marketing.publish.publish_listing", boom)
    with Session(db_engine) as s:
        code = _approved(s, tmp_path, WED)
        note = FakeNotifier()
        at = THU_SLOT + timedelta(minutes=1)
        assert tick(s, CFG, note, OPS, at, meta=FakeMeta(), assets_dir=tmp_path / "a") == [
            f"publish error {code}"]
        texts = [t for k, t in note.sent if k == "text"]
        assert any("Time to post" in t for t in texts)  # the reminder with the files
        assert "publishing stopped with an error (KeyError" in texts[-1]
        row = s.exec(select(ScheduleRow)).one()
        assert row.status == "QUEUED" and row.reminded_at is not None  # claimed, no re-post
        assert tick(s, CFG, note, OPS, at + timedelta(minutes=5), meta=FakeMeta()) == []


def test_tick_falls_back_to_reminder_on_failure(db_engine, tmp_path, no_digests):
    with Session(db_engine) as s:
        code = _approved(s, tmp_path, WED)
        note, meta = FakeNotifier(), FakeMeta(fail={"instagram": 2})
        tick(s, CFG, note, OPS, THU_SLOT + timedelta(minutes=1), meta=meta,
             assets_dir=tmp_path / "a")
        texts = [t for k, t in note.sent if k == "text"]
        assert any("Time to post" in t for t in texts)
        assert "couldn't publish to instagram" in texts[-1]
        assert "https://facebook.com/fb1" in texts[-1]
        row = s.exec(select(ScheduleRow)).one()
        assert row.status == "QUEUED" and s.get(Listing, code).status == "SCHEDULED"


def test_test_listings_are_never_published(db_engine, tmp_path, no_digests):
    with Session(db_engine) as s:
        _approved(s, tmp_path, WED, line="#test 2000 B")
        note, meta = FakeNotifier(), FakeMeta()
        done = tick(s, CFG, note, OPS, THU_SLOT + timedelta(minutes=1), meta=meta,
                    assets_dir=tmp_path / "a")
        assert done[0].startswith("reminded") and meta.calls == []
