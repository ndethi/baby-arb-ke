"""Reel video: timing, zoom alignment, layers and slides, a real (low frame rate) encode, and publishing."""

from __future__ import annotations

import subprocess
from datetime import timedelta
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
import respx
from baby_arb.marketing.publish import GRAPH, RUPLOAD, MetaError, publish_listing
from baby_arb.marketing.render import reel as rl
from baby_arb.marketing.tick import tick
from baby_arb.posting.tables import Listing, Publication, Render
from PIL import Image, ImageChops, ImageStat
from sqlmodel import Session, select

from tests.test_marketing_pipeline import CFG, model
from tests.test_marketing_publish import IG, FakeMeta, _approved, _client, fake_renderer
from tests.test_marketing_tick import OPS, THU_SLOT, WED, FakeNotifier


@pytest.mark.parametrize(("n", "low", "high"), [(1, 15, 15), (4, 15, 16), (6, 15, 30)])
def test_length_stays_between_15_and_30_seconds(n, low, high):
    total = n * rl.segment_seconds(n) - (n - 1) * rl.FADE
    assert low - 0.01 <= total <= high + 0.01


def _stills(colours):
    return [Image.new("RGB", (rl.W, rl.H), c) for c in colours]


def test_frame_count_and_zoom_meets_at_each_transition():
    stills = _stills([(200, 0, 0), (0, 200, 0)])
    out = list(rl.frames(stills, fps=4))
    seg, fade = round(rl.segment_seconds(2) * 4), round(rl.FADE * 4)
    assert len(out) == 2 * seg - fade
    # Odd stills zoom out from where the previous one ended, so overlays line up.
    assert rl._zoomed(stills[0], 1.0, True).size == (rl.W, rl.H)
    edge = Image.new("RGB", (rl.W, rl.H), (0, 0, 0))
    edge.paste((255, 255, 255), (0, 0, 40, 40))
    end_in, start_out = rl._zoomed(edge, 1.0, True), rl._zoomed(edge, 0.0, False)
    assert sum(ImageStat.Stat(ImageChops.difference(end_in, start_out)).mean) == 0


def _rgba(box, colour=(255, 255, 255, 255)):
    im = Image.new("RGBA", (rl.W, rl.H), (0, 0, 0, 0))
    im.paste(colour, box)
    return im


def test_text_layer_rises_and_fades_in_then_holds():
    text = _rgba((100, 1500, 600, 1600))
    start, mid, done = (rl.text_at(text, t) for t in (0.0, rl.TEXT_IN / 2, rl.TEXT_IN))
    assert start.getchannel("A").getbbox() is None  # invisible at the start
    box = mid.getchannel("A").getbbox()
    assert box is not None and box[1] > 1500  # still below its place, rising
    assert max(mid.getchannel("A").getdata()) < 255
    assert done is text


def test_chrome_holds_still_while_shots_slide_and_fades_into_end_card():
    chrome = _rgba((40, 40, 300, 100), (255, 255, 0, 255))
    a = rl.Shot(Image.new("RGB", (rl.W, rl.H), (200, 0, 0)), chrome, _rgba((0, 1400, 500, 1500)))
    b = rl.Shot(Image.new("RGB", (rl.W, rl.H), (0, 0, 200)), chrome, _rgba((0, 1400, 500, 1500)))
    end = rl.Shot(Image.new("RGB", (rl.W, rl.H), (0, 200, 0)))
    out = list(rl.frames([a, b, end], fps=4))
    seg, fade = round(rl.segment_seconds(3) * 4), round(rl.FADE * 4)
    assert len(out) == 3 * seg - 2 * fade
    mid_slide = out[seg - 1]  # last frame of shot a: b is halfway in
    assert mid_slide.getpixel((100, 70)) == (255, 255, 0)  # chrome unmoved
    assert mid_slide.getpixel((rl.W - 5, 960)) == (0, 0, 200)  # b entering from the right
    assert out[seg].getpixel((100, 1450))[0] < 50  # b's text waits for the slide to end
    last_into_end = out[2 * seg - fade - 1]
    assert last_into_end.getpixel((100, 70)) != (255, 255, 0)  # chrome fading out
    assert out[-1].getpixel((100, 70)) == (0, 200, 0)  # end card has no chrome


def test_layered_encode(tmp_path):
    shots = []
    for i, colour in enumerate([(200, 80, 80), (80, 200, 80)]):
        base, chrome, text = (tmp_path / f"{i}_{n}.png" for n in ("base", "chrome", "text"))
        Image.new("RGB", (270, 480), colour).save(base)
        Image.new("RGBA", (270, 480), (0, 0, 0, 0)).save(chrome)
        Image.new("RGBA", (270, 480), (255, 255, 255, 128)).save(text)
        shots.append((base, chrome, text))
    end = tmp_path / "end.png"
    Image.new("RGB", (270, 480), (0, 0, 0)).save(end)
    out = rl.render_reel([*shots, end], tmp_path / "reel.mp4", fps=2)
    info = subprocess.run([rl.ffmpeg_exe(), "-i", str(out)], capture_output=True,
                          text=True).stderr
    assert "Video: h264" in info and "1080x1920" in info


def test_real_encode_has_video_and_silent_audio(tmp_path):
    paths = []
    for i, colour in enumerate([(200, 80, 80), (80, 200, 80)]):
        path = tmp_path / f"{i}.png"
        Image.new("RGB", (270, 480), colour).save(path)
        paths.append(path)
    out = rl.render_reel(paths, tmp_path / "reel.mp4", fps=2)
    info = subprocess.run([rl.ffmpeg_exe(), "-i", str(out)], capture_output=True,
                          text=True).stderr
    assert "Video: h264" in info and "1080x1920" in info and "Audio: aac" in info
    assert "Duration: 00:00:1" in info  # 15 s
    assert not (tmp_path / "reel.part.mp4").exists()


def test_unreadable_still_raises(tmp_path):
    bad = tmp_path / "x.png"
    bad.write_text("not an image")
    with pytest.raises(rl.ReelError):
        rl.render_reel([bad], tmp_path / "r.mp4")


# --------------------------------------------------------------------------- publishing

@respx.mock
def test_instagram_reel_uploads_bytes_then_publishes(tmp_path):
    video = tmp_path / "reel.mp4"
    video.write_bytes(b"\x00\x00mp4data")
    media = respx.post(f"{GRAPH}/{IG}/media").mock(return_value=httpx.Response(
        200, json={"id": "rc1", "uri": f"{RUPLOAD}/rc1"}))
    upload = respx.post(f"{RUPLOAD}/rc1").mock(return_value=httpx.Response(
        200, json={"success": True}))
    states = iter(["IN_PROGRESS", "IN_PROGRESS", "FINISHED"])
    respx.get(f"{GRAPH}/rc1").mock(side_effect=lambda req: httpx.Response(
        200, json={"status_code": next(states)}))
    respx.post(f"{GRAPH}/{IG}/media_publish").mock(return_value=httpx.Response(
        200, json={"id": "r9"}))
    respx.get(f"{GRAPH}/r9").mock(return_value=httpx.Response(
        200, json={"permalink": "https://instagram.com/reel/r9"}))
    assert _client().instagram_reel("cap", video) == ("r9", "https://instagram.com/reel/r9")
    sent = media.calls[0].request.content.decode()
    assert "media_type=REELS" in sent and "upload_type=resumable" in sent
    assert "share_to_feed=false" in sent
    headers = upload.calls[0].request.headers
    assert headers["Authorization"] == "OAuth tok" and headers["file_size"] == "9"
    assert headers["offset"] == "0" and upload.calls[0].request.content == video.read_bytes()


class ReelMeta(FakeMeta):
    def __init__(self, reel_fails: int = 0, **kw):
        super().__init__(**kw)
        self.reel_fails = reel_fails

    def instagram_reel(self, caption, video):
        self.calls.append(("reel", video.name))
        if self.reel_fails:
            self.reel_fails -= 1
            raise MetaError("reel down")
        return "rl1", "https://instagram.com/reel/rl1"


def test_reel_published_once_alongside_the_feed(db_engine, tmp_path):
    with Session(db_engine) as s:
        code = _approved(s, tmp_path, WED)
        video = tmp_path / "reel.mp4"
        video.write_bytes(b"mp4")
        meta = ReelMeta()
        listing = s.get(Listing, code)
        result = publish_listing(s, meta, listing, None, tmp_path / "o", reel=video)
        assert sorted((p.platform, p.kind) for p in result.live) == [
            ("facebook", "feed"), ("instagram", "feed"), ("instagram", "reel")]
        assert publish_listing(s, meta, listing, None, tmp_path / "o", reel=video).live == []
        assert [c[0] for c in meta.calls].count("reel") == 1


class VideoNotifier(FakeNotifier):
    def send_video(self, chat_id, path, caption=None):
        assert chat_id == OPS and Path(path).is_file()
        self.sent.append(("video", Path(path).name))
        return {}


@pytest.fixture
def stub_reel(monkeypatch):
    calls = []

    def fake(stills, out, fps=rl.FPS):
        calls.append([tuple(Path(x).name for x in p) if isinstance(p, tuple) else Path(p).name
                      for p in stills])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"mp4")
        return out

    monkeypatch.setattr(rl, "render_reel", fake)
    monkeypatch.setattr("baby_arb.marketing.tick.DIGESTS", ())
    return calls


def test_tick_publishes_reel_and_sends_mp4_for_tiktok(db_engine, tmp_path, stub_reel):
    with Session(db_engine) as s:
        code = _approved(s, tmp_path, WED)
        note, meta = VideoNotifier(), ReelMeta()
        tick(s, CFG, note, OPS, THU_SLOT + timedelta(minutes=1), meta=meta,
             assets_dir=tmp_path / "a", reels=True)
        # The Reel (for Instagram) and the clean TikTok video, from the round's frames.
        assert stub_reel == [["tiktok_1.png"], ["tiktok_1.png"]]
        assert ("video", "tiktok.mp4") in note.sent  # no TikTok login: sent to post by hand
        assert ("video", "reel.mp4") not in note.sent  # the Reel is already on Instagram
        last = [t for k, t in note.sent if k == "text"][-1]
        assert "Instagram Reel: https://instagram.com/reel/rl1" in last
        assert s.get(Listing, code).status == "LIVE"
        assert s.exec(select(Render).where(Render.asset == "reel")).one()


def test_reel_uses_studio_layers_and_end_card(db_engine, tmp_path, stub_reel):
    from baby_arb.marketing import pipeline as pl
    from baby_arb.marketing.render.static import end_card_path, layer_paths

    with Session(db_engine) as s:
        code = _approved(s, tmp_path, WED)
        frame = Path(s.exec(select(Render).where(Render.listing_code == code,
                                                 Render.asset == "tiktok_1")).one().path)
        for layer in layer_paths(frame):
            Image.new("RGBA", (10, 10)).save(layer)
        Image.new("RGB", (10, 10)).save(end_card_path(frame.parent))
        pl.reel_for(s, s.get(Listing, code), tmp_path / "a")
        assert stub_reel == [[("tiktok_1_base.png", "tiktok_1_chrome.png", "tiktok_1_text.png"),
                              "end.png"]]


def test_failed_reel_still_goes_live(db_engine, tmp_path, stub_reel):
    with Session(db_engine) as s:
        code = _approved(s, tmp_path, WED)
        note, meta = VideoNotifier(), ReelMeta(reel_fails=2)
        tick(s, CFG, note, OPS, THU_SLOT + timedelta(minutes=1), meta=meta,
             assets_dir=tmp_path / "a", reels=True)
        assert s.get(Listing, code).status == "LIVE"
        last = [t for k, t in note.sent if k == "text"][-1]
        assert "The Reel didn't publish (reel down)" in last
        failed = s.exec(select(Publication).where(Publication.status == "FAILED")).one()
        assert (failed.platform, failed.kind) == ("instagram", "reel")


async def test_bot_sends_reel_after_preview(db_engine, tmp_path, stub_reel):
    from types import SimpleNamespace

    from baby_arb.marketing.bot import handlers as h
    from baby_arb.marketing.bot.auth import Access

    with Session(db_engine) as s:
        code = _approved(s, tmp_path, WED)
    deps = h.BotDeps(engine=db_engine, load_cfg=lambda: CFG, assets_dir=tmp_path / "a",
                     access=Access(frozenset({1}), frozenset({1, OPS})), ops_chat_id=OPS,
                     renderer=fake_renderer, completer=model(), notifier_factory=None,
                     tick_enabled=False, reels=True)
    bot = SimpleNamespace(send_video=AsyncMock(), send_message=AsyncMock())
    await h._send_reel(SimpleNamespace(bot=bot), deps, OPS, code)
    assert bot.send_video.await_args.kwargs["caption"] == f"{code} · Reel"
    bot.send_message.assert_not_awaited()

