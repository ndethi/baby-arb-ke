"""Recall check: CPSC client (mocked), matching rules, and the drop flow verdicts."""

from __future__ import annotations

import json

import httpx
import pytest
import respx
from baby_arb.marketing import pipeline as pl
from baby_arb.marketing.bot.cards import step_messages
from baby_arb.marketing.identify import Identification
from baby_arb.marketing.recall import CPSC_URL, check_recall, cpsc_fetch, make_recall
from baby_arb.posting.screen import screen
from baby_arb.posting.tables import Listing, SafetyVerdictRow
from sqlmodel import Session, select

from tests.test_marketing_pipeline import CFG, NOW, PHOTO, fake_renderer, model

# Synthetic CPSC rows, shaped like the real API's JSON.
GRACO_HIGH_CHAIR = {"RecallNumber": "10171", "RecallDate": "2010-03-18T00:00:00",
                    "Title": "Graco Recalls Harmony High Chairs Due to Fall Hazard",
                    "URL": "https://www.cpsc.gov/Recalls/2010/10171",
                    "Products": [{"Name": "Graco Harmony High Chairs", "Model": "3171"}]}
GRACO_STROLLERS = {"RecallNumber": "15032", "RecallDate": "2014-11-20T00:00:00",
                   "Title": "Graco Recalls 11 Models of Strollers Due to Fingertip Hazard",
                   "Products": [{"Name": "Aspen, Breeze, Capri, Cirrus, Glider strollers",
                                 "Model": ""}]}
GRACO = [GRACO_HIGH_CHAIR, GRACO_STROLLERS]


def _fetch(rows):
    calls = []

    def fetch(brand):
        calls.append(brand)
        return rows

    fetch.calls = calls
    return fetch


def test_model_named_in_a_recall_is_recalled():
    result = check_recall("Graco", "Harmony", "Graco Harmony high chair", _fetch(GRACO))
    assert result.status == "recalled" and "10171" in result.detail
    assert result.matches[0]["url"].endswith("10171")


def test_model_in_product_list_and_plural_title_words():
    assert check_recall("Graco", "Glider", "Graco Glider stroller",
                        _fetch(GRACO)).status == "recalled"


def test_generic_words_alone_only_ask_for_review():
    result = check_recall("Graco", None, "Graco high chair", _fetch(GRACO))
    assert result.status == "possible" and "10171" in result.detail


def test_other_models_of_the_brand_are_clear_with_a_count():
    result = check_recall("Graco", "FastAction Fold", "Graco FastAction Fold stroller",
                          _fetch(GRACO))
    assert result.status == "clear" and result.detail.startswith("2 CPSC recall(s) for Graco")


def test_recall_naming_part_of_the_model_family_asks_for_review():
    family = {"RecallNumber": "20001", "RecallDate": "2020-01-01T00:00:00",
              "Title": "Graco Recalls FastAction Fold Strollers Due to Fall Hazard",
              "Products": [{"Name": "FastAction Fold strollers", "Model": ""}]}
    result = check_recall("Graco", "FastAction Fold Click Connect",
                          "Graco FastAction Fold Click Connect stroller", _fetch([family]))
    assert result.status == "possible" and "20001" in result.detail


def test_one_shared_model_word_is_not_a_match():
    result = check_recall("Graco", "Fold Lite", "Graco Fold Lite stroller",
                          _fetch([GRACO_HIGH_CHAIR]))
    assert result.status == "clear"


def test_brand_without_recalls_is_clear():
    assert check_recall("Huanger", None, "Huanger Music Walker", _fetch([])).detail == (
        "no CPSC recalls for Huanger")


def test_no_brand_or_unreachable_is_unknown():
    fetch = _fetch(GRACO)
    assert check_recall(None, None, "Baby activity walker", fetch).status == "unknown"
    assert fetch.calls == []
    assert check_recall("Graco", None, "x", _fetch(None)).status == "unknown"


@respx.mock
def test_cpsc_fetch_searches_title_and_manufacturer_and_merges():
    route = respx.get(CPSC_URL).mock(side_effect=[
        httpx.Response(200, json=[GRACO_HIGH_CHAIR]),
        httpx.Response(200, json=[GRACO_HIGH_CHAIR, GRACO_STROLLERS]),
    ])
    rows = cpsc_fetch(httpx.Client())("Graco")
    assert sorted(r["RecallNumber"] for r in rows) == ["10171", "15032"]
    params = [dict(c.request.url.params) for c in route.calls]
    assert params == [{"format": "json", "RecallTitle": "Graco"},
                      {"format": "json", "Manufacturer": "Graco"}]


@respx.mock
@pytest.mark.parametrize("response", [httpx.Response(503), httpx.Response(200, text="<html>"),
                                      httpx.Response(200, json={"error": "x"})])
def test_cpsc_failure_is_unknown_never_clear(response):
    respx.get(CPSC_URL).mock(return_value=response)
    check = make_recall(cpsc_fetch(httpx.Client()))
    assert check("Graco", "Harmony", "Graco Harmony").status == "unknown"


def test_screen_maps_recall_status():
    assert screen("wooden stacking rings", recall="clear").verdict == "PASS"
    assert screen("wooden stacking rings", recall="clear").recall_source == "cpsc"
    assert screen("wooden stacking rings", recall="recalled").reasons == ["recalled"]
    assert screen("wooden stacking rings", recall="recalled").verdict == "BLOCK"
    assert screen("wooden stacking rings", recall="possible").reasons == ["possible_recall"]
    assert screen("wooden stacking rings", recall="unknown").reasons == ["recall_unknown"]
    assert screen("wooden stacking rings").reasons == ["recall_not_checked"]


# --------------------------------------------------------------------------- drop flow

HIGH_CHAIR = Identification(brand="Graco", model="Harmony", category="high_chair",
                            item_name="High Chair", confidence=0.95)
RINGS = Identification(brand="Graco", model="Stack Rings", category="toy",
                       item_name="Stacking Rings", confidence=0.95)


@pytest.fixture
def ctx(db_engine, tmp_path):
    with Session(db_engine) as session:
        yield pl.Context(session=session, cfg=CFG, assets_dir=tmp_path / "a", actor="111",
                         now=NOW, renderer=fake_renderer, completer=model(),
                         identifier=lambda photos: HIGH_CHAIR,
                         recall=make_recall(_fetch(GRACO)))


def test_known_recalled_model_is_blocked(ctx):
    step = pl.intake(ctx, [PHOTO], "2000 B")
    assert isinstance(step, pl.Blocked)
    listing = ctx.session.get(Listing, step.code)
    assert listing.status == "BLOCKED"
    verdict = ctx.session.exec(select(SafetyVerdictRow)).one()
    assert verdict.recall_source == "cpsc" and "10171" in json.loads(verdict.reasons)[0]
    text = step_messages(step)[0].text
    assert "matches a safety recall" in text and "Harmony" in text


def test_clear_recall_shows_on_the_preview(ctx):
    ctx.identifier = lambda photos: RINGS
    step = pl.intake(ctx, [PHOTO], "800 A")
    assert isinstance(step, pl.Preview)
    assert any(line.endswith("2 CPSC recall(s) for Graco, none name this item.")
               for line in step.info)
    verdict = ctx.session.exec(select(SafetyVerdictRow)).one()
    assert verdict.verdict == "PASS" and verdict.recall_source == "cpsc"


def test_recall_rechecked_when_the_title_changes(ctx):
    fetch = _fetch(GRACO)
    ctx.recall = make_recall(fetch)
    ctx.identifier = lambda photos: RINGS
    step = pl.intake(ctx, [PHOTO], "800 A")
    assert len(fetch.calls) == 1
    step = pl.edit(ctx, step.code, "title Graco Harmony high chair")
    assert len(fetch.calls) == 2
    # A typed title has no separate model field: every word matching is REVIEW, not BLOCK.
    assert isinstance(step, pl.Preview) and step.needs_check
    assert any("may match CPSC recall 10171" in line for line in step.info)
