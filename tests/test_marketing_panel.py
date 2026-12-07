"""Panel template (the default look) and the Cloudflare image provider.

Real renders need a browser and are skipped without one. Cloudflare is mocked.
"""

from __future__ import annotations

import base64
import io
import json
from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest
import respx
from baby_arb.config import Settings
from baby_arb.marketing import edits as ed
from baby_arb.marketing.llm import CF_BASE, generate_image
from baby_arb.marketing.render import seasons
from baby_arb.marketing.render.layout import Layout
from baby_arb.marketing.render.static import ListingView, end_card_path, layer_paths
from baby_arb.posting.tables import LlmCall
from PIL import Image
from sqlmodel import Session, select

from tests.test_marketing_render import TITLED, _render, browser  # noqa: F401

NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
CF_URL = f"{CF_BASE}/acct123/ai/run/@cf/black-forest-labs/flux-1-schnell"


def _png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), (90, 140, 90)).save(buf, "PNG")
    return buf.getvalue()


def _cf_settings(**overrides):
    base = dict(cf_account_id="acct123", cf_api_token="test-cf", llm_daily_call_cap=3,
                llm_daily_cap_usd=Decimal("1"), _env_file=None)
    base.update(overrides)
    return Settings(**base)


# --------------------------------------------------------------------------- cloudflare

@respx.mock
def test_cloudflare_is_the_default_provider_and_sends_prompt_and_steps(db_engine):
    route = respx.post(CF_URL).mock(return_value=httpx.Response(
        200, json={"success": True, "result": {"image": base64.b64encode(_png()).decode()}}))
    result = generate_image("backdrop", "an empty room", aspect_ratio="9:16",
                            settings=_cf_settings(), engine=db_engine, now=NOW)
    assert not result.degraded and result.data == _png()
    req = route.calls.last.request
    assert req.headers["Authorization"] == "Bearer test-cf"
    assert json.loads(req.content) == {"prompt": "an empty room", "steps": 8}  # no size or seed
    with Session(db_engine) as s:
        [row] = list(s.exec(select(LlmCall)))
    assert (row.provider, row.status, row.cost_usd) == ("cloudflare", "ok", Decimal("0"))


@respx.mock
def test_cloudflare_errors_degrade_without_leaking_the_token(db_engine):
    respx.post(CF_URL).mock(return_value=httpx.Response(
        400, json={"success": False, "errors": [{"message": "AiError: Bad input", "code": 5006}]}))
    result = generate_image("backdrop", "x", aspect_ratio="4:5", settings=_cf_settings(),
                            engine=db_engine, now=NOW)
    assert result.degraded and "Bad input" in (result.reason or "")
    with Session(db_engine) as s:
        [row] = list(s.exec(select(LlmCall)))
    assert row.status == "error" and "test-cf" not in (row.error or "")


def test_cloudflare_without_credentials_makes_no_call(db_engine):
    result = generate_image("backdrop", "x", aspect_ratio="4:5",
                            settings=_cf_settings(cf_api_token=None), engine=db_engine, now=NOW)
    assert result.degraded and "CF_API_TOKEN" in (result.reason or "")


# --------------------------------------------------------------------------- colours and edits

@pytest.mark.parametrize("name", seasons.SEASONS)
def test_panel_colours_keep_the_cta_and_price_visible(name):
    c = seasons.panel_colors(seasons.THEMES[name])
    assert abs(seasons.luminance(c["cta"]) - seasons.luminance(c["panel"])) >= 0.1
    assert seasons.luminance(c["price"]) > seasons.luminance(c["panel"]) + 0.3
    assert c["cta_ink"] == seasons.ink_on(c["cta"])


def test_panel_template_edits():
    assert ed.parse_rules("use the panel template") == [ed.EditOp(op="set_template",
                                                                   value="panel")]
    panel = {"layout": {"template": "panel"}}
    assert ed.validate_op(ed.EditOp(op="move", target="price", value="top-right"), "", panel)
    assert ed.validate_op(ed.EditOp(op="set_season", value="xmas"), "xmas look", panel) == []


# --------------------------------------------------------------------------- renders

PANEL = Layout(photo_order=[1, 2, 3])  # the default template


@pytest.mark.parametrize("view", [TITLED, ListingView("L-0003", 4500, "A", None, seller=True),
                                  ListingView("P-0011", 900, None, None)])
@pytest.mark.parametrize("season", [None, "xmas", "black_friday"])
def test_panel_renders_clean(browser, tmp_path, view, season):  # noqa: F811
    layout = PANEL.model_copy(update={"season": season})
    result = _render(browser, tmp_path, view, layout)
    assert result.all_issues == []
    html = (tmp_path / "out" / "_html" / "feed.html").read_text()
    assert 'class="panel"' in html


def test_panel_writes_video_layers_and_end_card(browser, tmp_path):  # noqa: F811
    result = _render(browser, tmp_path, TITLED, PANEL)
    for name in ("tiktok_1", "tiktok_2", "tiktok_3"):
        _, chrome, text = layer_paths(result.paths[name])
        for layer in (chrome, text):
            assert Image.open(layer).getchannel("A").getextrema()[0] == 0
    assert end_card_path(result.paths["tiktok_1"].parent).is_file()

