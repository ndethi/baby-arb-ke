"""AI backdrops: the Gemini image call, the scene library, render wiring and edits.

No real network: Gemini is mocked with respx. Scenes are synthetic PNGs.
"""

from __future__ import annotations

import base64
import io
import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
import respx
from baby_arb.config import Settings
from baby_arb.marketing.edits import EditOp, parse_rules, validate_op
from baby_arb.marketing.llm import GEMINI_BASE, ImageResult, generate_image
from baby_arb.marketing.render import backdrops as bd
from baby_arb.marketing.render.layout import Layout
from baby_arb.marketing.render.static import (
    FEED,
    STORY,
    ListingView,
    RenderError,
    build_context,
    open_browser,
    render_listing,
)
from baby_arb.posting.tables import LlmCall
from PIL import Image
from sqlmodel import Session, select

NOW = datetime(2026, 12, 6, 9, 0, tzinfo=UTC)
URL = f"{GEMINI_BASE}/models/gemini-2.5-flash-image:generateContent"


def _png(color=(200, 60, 60), size=(40, 50)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "PNG")
    return buf.getvalue()


def _settings(**overrides):
    base = dict(image_provider="gemini", image_model="gemini-2.5-flash-image",
                image_price_usd=Decimal("0.039"), gemini_api_key="test-gemini", llm_daily_call_cap=3,
                llm_daily_cap_usd=Decimal("1"), _env_file=None)
    base.update(overrides)
    return Settings(**base)


def _ok(data: bytes = b"", mime="image/png"):
    data = data or _png()
    return httpx.Response(200, json={"candidates": [{"content": {"parts": [
        {"text": "here you go"},
        {"inlineData": {"mimeType": mime, "data": base64.b64encode(data).decode()}},
    ]}}]})


def _rows(engine):
    with Session(engine) as s:
        return list(s.exec(select(LlmCall)))


# --------------------------------------------------------------------------- llm.generate_image

@respx.mock
def test_generate_image_returns_bytes_and_logs_cost(db_engine):
    route = respx.post(URL).mock(return_value=_ok())
    result = generate_image("backdrop", "an empty room", aspect_ratio="4:5",
                            settings=_settings(), engine=db_engine, now=NOW)
    assert not result.degraded
    assert result.data is not None and result.data.startswith(b"\x89PNG")
    req = route.calls.last.request
    assert req.headers["x-goog-api-key"] == "test-gemini"
    assert "test-gemini" not in str(req.url)  # the key never goes in the URL
    sent = json.loads(req.content)
    assert sent["generationConfig"]["imageConfig"] == {"aspectRatio": "4:5"}
    [row] = _rows(db_engine)
    assert (row.status, row.provider, row.cost_usd) == ("ok", "gemini", Decimal("0.039"))


@respx.mock
def test_generate_image_respects_the_shared_daily_cap(db_engine):
    route = respx.post(URL).mock(return_value=_ok())
    s = _settings(llm_daily_call_cap=1)
    assert not generate_image("backdrop", "x", aspect_ratio="9:16", settings=s,
                              engine=db_engine, now=NOW).degraded
    capped = generate_image("backdrop", "x", aspect_ratio="9:16", settings=s,
                            engine=db_engine, now=NOW)
    assert capped.degraded and "daily cap" in (capped.reason or "")
    assert route.call_count == 1
    assert [r.status for r in _rows(db_engine)] == ["ok", "capped"]


def test_generate_image_without_a_key_makes_no_call(db_engine):
    result = generate_image("backdrop", "x", aspect_ratio="4:5",
                            settings=_settings(gemini_api_key=None), engine=db_engine, now=NOW)
    assert result.degraded and "GEMINI_API_KEY" in (result.reason or "")


@respx.mock
@pytest.mark.parametrize("response", [
    httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "no"}]}}]}),
    httpx.Response(200, json={"promptFeedback": {"blockReason": "SAFETY"}}),
    httpx.Response(429, json={"error": {"message": "quota"}}),
])
def test_generate_image_degrades_on_provider_problems(db_engine, response):
    respx.post(URL).mock(return_value=response)
    result = generate_image("backdrop", "x", aspect_ratio="4:5", settings=_settings(),
                            engine=db_engine, now=NOW)
    assert result.degraded and result.data is None
    [row] = _rows(db_engine)
    assert row.status == "error" and "test-gemini" not in (row.error or "")


# --------------------------------------------------------------------------- library

def _maker(results):
    calls = []

    def make(prompt, aspect):
        calls.append((prompt, aspect))
        return results.pop(0)
    return make, calls


def test_prompts_describe_an_empty_room_and_name_nothing_to_avoid():
    # FLUX draws whatever is named, even after "no", so these words never appear.
    banned = ("baby", "toy", "teddy", "crib", "cot", "nursery", "product", "people", "person",
              "child", "text", "logo", " no ")
    for look in bd.LOOKS:
        p = bd.prompt_for(look, "4:5").lower()
        assert "empty" in p and not [w for w in banned if w in p], (look, p)


def test_make_writes_numbered_scenes_and_keeps_existing(tmp_path):
    folder = tmp_path / "xmas" / "4x5"
    folder.mkdir(parents=True)
    (folder / "01.png").write_bytes(_png())
    make, calls = _maker([ImageResult(_png(), False, mime="image/png"),
                          ImageResult(_png(), False, mime="image/jpeg")])
    res = bd.make(tmp_path, "xmas", "4:5", 2, make)
    assert [p.name for p in res.written] == ["02.png", "03.jpg"]
    assert res.errors == []
    assert all(a == "4:5" for _, a in calls) and "Christmas" in calls[0][0]


def test_make_stops_at_the_first_degraded_call(tmp_path):
    make, calls = _maker([ImageResult(None, True, "daily cap reached"),
                          ImageResult(_png(), False)])
    res = bd.make(tmp_path, bd.EVERYDAY, "9:16", 2, make)
    assert res.written == [] and res.errors == ["daily cap reached"] and len(calls) == 1


def test_make_skips_data_that_is_not_an_image(tmp_path):
    make, _ = _maker([ImageResult(b"<html>nope</html>", False), ImageResult(_png(), False)])
    res = bd.make(tmp_path, bd.EVERYDAY, "9:16", 2, make)
    assert [p.name for p in res.written] == ["01.png"] and len(res.errors) == 1


@pytest.mark.parametrize("look,aspect,count", [
    ("halloween", "4:5", 1), (bd.EVERYDAY, "1:1", 1), (bd.EVERYDAY, "4:5", 0),
    (bd.EVERYDAY, "4:5", bd.MAX_PER_CALL + 1),
])
def test_make_rejects_bad_arguments(tmp_path, look, aspect, count):
    with pytest.raises(ValueError):
        bd.make(tmp_path, look, aspect, count, lambda p, a: ImageResult(_png(), False))


def test_pick_is_stable_per_code_and_per_season(tmp_path):
    for look in (bd.EVERYDAY, "xmas"):
        for aspect in ("4x5", "9x16"):
            folder = tmp_path / look / aspect
            folder.mkdir(parents=True)
            for n in (1, 2, 3):
                (folder / f"{n:02d}.png").write_bytes(_png())
    first = bd.pick(tmp_path, None, "feed", "P-0007")
    assert first is not None and first.parent == tmp_path / "everyday" / "4x5"
    assert bd.pick(tmp_path, None, "feed", "P-0007") == first
    assert bd.pick(tmp_path, "xmas", "story", "P-0007").parent == tmp_path / "xmas" / "9x16"
    assert bd.pick(tmp_path, "easter", "feed", "P-0007") is None  # no easter scenes yet
    assert len({bd.pick(tmp_path, None, "feed", f"P-{n:04d}") for n in range(40)}) > 1


def test_backdrop_dir_follows_the_switch():
    assert bd.backdrop_dir(Settings(_env_file=None)) is None
    on = Settings(backdrops_enabled=True, backdrops_dir="x/y", _env_file=None)
    assert bd.backdrop_dir(on) == Path("x/y")


# --------------------------------------------------------------------------- render context

VIEW = ListingView("P-0007", 2000, "B", "0-36m")


def test_context_uses_the_scene_and_drops_drawn_decorations(tmp_path):
    scene = tmp_path / "s.png"
    scene.write_bytes(_png())
    photo = tmp_path / "p.png"
    photo.write_bytes(_png())
    lay = Layout(photo_order=[1], season="xmas")
    plain = build_context(VIEW, lay, STORY, photo, "center", True)
    assert plain["backdrop_src"] is None and plain["deco"]
    ctx = build_context(VIEW, lay, STORY, photo, "center", True, backdrop=scene)
    assert ctx["backdrop_src"] == scene.resolve().as_uri() and ctx["deco"] == []
    assert ctx["season"] is not None  # ribbon and colours stay
    classic = build_context(VIEW, Layout(template="classic"), FEED, photo, "center", True,
                            backdrop=scene)
    assert classic["backdrop_src"] is None


# --------------------------------------------------------------------------- edits

@pytest.mark.parametrize("text,value", [
    ("no ai background", "off"), ("remove the background", "off"),
    ("hide backdrop", "off"), ("bring back the background", "on"),
])
def test_background_edits_toggle_the_backdrop(text, value):
    assert parse_rules(text) == [EditOp(op="toggle", target="backdrop", value=value)]


def test_the_backdrop_cannot_be_resized():
    assert validate_op(EditOp(op="resize", target="backdrop", value="up"), "", {})


# --------------------------------------------------------------------------- real render

@pytest.fixture(scope="module")
def browser():
    try:
        with open_browser() as b:
            yield b
    except RenderError as exc:
        pytest.skip(f"no browser: {exc}")


def test_render_with_scenes_keeps_the_photo_untouched_and_checks_clean(browser, tmp_path):
    root = tmp_path / "lib"
    for aspect, size, color in (("4x5", (108, 135), (30, 120, 60)),
                                ("9x16", (108, 192), (30, 60, 160))):
        folder = root / bd.EVERYDAY / aspect
        folder.mkdir(parents=True)
        (folder / "01.png").write_bytes(_png(color, size))
    photo = tmp_path / "photo.png"
    photo.write_bytes(_png((240, 240, 240), (800, 1000)))
    before = photo.read_bytes()
    result = render_listing(VIEW, {1: photo}, Layout(photo_order=[1]), tmp_path / "out",
                            browser=browser, backdrop_dir=root)
    assert result.issues["feed"] == [] and result.issues["story"] == []
    assert photo.read_bytes() == before
    feed_html = (tmp_path / "out" / "_html" / "feed.html").read_text()
    assert "4x5/01.png" in feed_html and 'class="full"' not in feed_html
    story_html = (tmp_path / "out" / "_html" / "story.html").read_text()
    assert "9x16/01.png" in story_html
    with Image.open(result.paths["feed"]) as im:
        r, g, b = im.convert("RGB").getpixel((20, 700))  # the scene shows beside the card
        assert g > r and g > b


# --------------------------------------------------------------------------- random scenes

def test_pick_uses_the_listing_seed_and_falls_back_to_the_code(tmp_path):
    folder = tmp_path / bd.EVERYDAY / "4x5"
    folder.mkdir(parents=True)
    for n in (1, 2, 3):
        (folder / f"{n:02d}.png").write_bytes(_png())
    assert bd.pick(tmp_path, None, "feed", "P-0007", seed=4).name == "02.png"
    assert bd.pick(tmp_path, None, "feed", "P-0007", seed=5).name == "03.png"
    assert bd.pick(tmp_path, None, "feed", "P-0007") == bd.pick(tmp_path, None, "feed", "P-0007")
    assert len({bd.new_seed() for _ in range(50)}) > 1


@pytest.mark.parametrize("text", ["new background", "another background please",
                                  "different scene", "change the backdrop"])
def test_new_background_edit_moves_to_the_next_scene(text):
    from baby_arb.marketing.edits import apply_layout_and_fields

    [op] = parse_rules(text)
    assert op == EditOp(op="new_scene")
    out = apply_layout_and_fields([op], {}, Layout(scene_seed=7), "", "")
    assert out.layout.scene_seed == 8
    fresh = apply_layout_and_fields([op], {}, Layout(), "", "")
    assert fresh.layout.scene_seed is not None
    assert validate_op(op, text, {"layout": {"template": "classic"}})
    assert validate_op(op, text, {"layout": {"template": "panel"}}) == []
