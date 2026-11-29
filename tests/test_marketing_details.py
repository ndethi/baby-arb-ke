"""Richer details: printed features, missed set items, label photos, exact-model recalls."""

from __future__ import annotations

import json

import pytest
from baby_arb.marketing import pipeline as pl
from baby_arb.marketing.identify import Identification, Part, identify
from baby_arb.marketing.llm import LLMResult
from baby_arb.marketing.lookup import LookupResult, search_name
from baby_arb.marketing.recall import RecallCheck, check_recall
from baby_arb.posting.tables import Listing
from PIL import Image
from sqlmodel import Session

from tests.test_marketing_pipeline import CFG, NOW, PHOTO, fake_renderer, model


def _reply(payload):
    def completer(purpose, messages, **kw):
        return LLMResult(json.dumps(payload), False)
    return completer


@pytest.fixture
def photo(tmp_path):
    path = tmp_path / "p.jpg"
    Image.new("RGB", (400, 300)).save(path)
    return path


BOTTLES = {"brand": "Dr. Brown's", "model": "Natural Flow", "category": "feeding",
           "item_name": "bottles (x4)", "confidence": 0.95,
           "printed_features": [{"label": "Capacity", "value": "250 ml / 8 oz"},
                                {"label": "Anti-colic", "value": "Anti-Colic vent system"},
                                {"label": "Warranty", "value": "lifetime guarantee"}]}


def test_printed_features_must_be_in_the_text_read(photo):
    ident = identify([photo], _reply({
        "items": [BOTTLES], "brands_seen": ["Dr. Brown's", "Tommee Tippee"],
        "visible_text": ["Dr. Brown's", "Natural Flow", "250 ml / 8 oz", "Anti-Colic",
                         "vent system", "tommee tippee"]}))
    assert ident.parts[0].printed == (("Capacity", "250 ml / 8 oz"),
                                      ("Anti-colic", "Anti-Colic vent system"))
    assert ident.unlisted_brands == ["Tommee Tippee"]


def test_search_name_drops_counts():
    assert search_name("Dr. Brown's baby bottles (x4)") == "Dr. Brown's baby bottles"
    assert search_name("Graco Modes x2 stroller") == "Graco Modes stroller"


def test_exact_model_number_settles_possible_recalls():
    rows = [{"RecallNumber": "16199", "RecallDate": "2016-06-21",
             "Title": "Tommee Tippee Electric Bottle and Food Warmers Recalled",
             "Products": [{"Name": "Electric bottle and food warmer", "Model": "422011"}]}]
    fetch = lambda brand: rows  # noqa: E731
    title = "Tommee Tippee electric bottle warmer"
    assert check_recall("Tommee Tippee", None, title, fetch).status == "possible"
    assert check_recall("Tommee Tippee", "422011", title, fetch).status == "recalled"
    assert check_recall("Tommee Tippee", "423220", title, fetch).status == "clear"


# --------------------------------------------------------------------------- the drop flow

ONE = Identification(brand="Dr. Brown's", model="Natural Flow", category="feeding",
                     item_name="bottles (x4)", confidence=0.95, brands_seen=(
                         "Dr. Brown's", "Tommee Tippee"),
                     parts=(Part("Dr. Brown's", "Natural Flow", "feeding", "bottles (x4)", 0.95,
                                 printed=(("Capacity", "250 ml"), ("Anti-colic", "Yes"))),))
LABEL = Identification(brand="Tommee Tippee", category="feeding", item_name="warmer",
                       confidence=0.9,
                       parts=(Part("Tommee Tippee", None, "feeding", "warmer", 0.9,
                                   model_number="422011", manufacture_date="2015-03"),))


@pytest.fixture
def ctx(db_engine, tmp_path):
    def recall(brand, model_name, title):
        if brand == "Tommee Tippee":
            if model_name == "422011":
                return RecallCheck("recalled", "CPSC recall 16199 (2016-06-21): warmers")
            return RecallCheck("possible", "may match CPSC recall 16199")
        return RecallCheck("clear", f"no CPSC recalls for {brand}")

    with Session(db_engine) as session:
        yield pl.Context(session=session, cfg=CFG, assets_dir=tmp_path / "a", actor="111",
                         now=NOW, renderer=fake_renderer, completer=model(),
                         identifier=lambda photos: ONE, recall=recall,
                         lookup=lambda title, brand: LookupResult())


def test_missed_brand_is_asked_and_added_to_the_set(ctx):
    step = pl.intake(ctx, [PHOTO], "5000 B")
    assert isinstance(step, pl.Need) and step.what == "set_extra"
    assert "I also see Tommee Tippee" in step.message
    step = pl.answer(ctx, step.code, "set_extra", "bottle warmer")
    assert isinstance(step, pl.Preview)
    listing = ctx.session.get(Listing, step.code)
    assert listing.title == "Dr. Brown's Natural Flow & Tommee Tippee bottle warmer"
    assert step.needs_check  # bottle REVIEW + possible recall on the warmer
    assert any("label P-0001" in w for w in step.warnings)


def test_no_means_not_part_of_the_set(ctx):
    step = pl.intake(ctx, [PHOTO], "2500 B")
    step = pl.answer(ctx, step.code, "set_extra", "no")
    assert isinstance(step, pl.Preview)
    assert ctx.session.get(Listing, step.code).title == "Dr. Brown's Natural Flow"


def test_printed_features_reach_the_caption(ctx):
    step = pl.answer(ctx, pl.intake(ctx, [PHOTO], "2500 B").code, "set_extra", "no")
    assert "• Capacity: 250 ml" in step.caption_ig and "• Anti-colic: Yes" in step.caption_ig
    assert "Capacity: 250 ml (photo)" in step.info


def test_label_photo_with_a_recalled_model_blocks(ctx):
    step = pl.intake(ctx, [PHOTO], "5000 B")
    step = pl.answer(ctx, step.code, "set_extra", "bottle warmer")
    ctx.identifier = lambda photos: LABEL
    step = pl.label(ctx, step.code, [PHOTO])
    assert isinstance(step, pl.Blocked) and "16199" in step.reasons[0]
    assert ctx.session.get(Listing, step.code).status == "BLOCKED"


def test_unreadable_label_asks_again(ctx):
    step = pl.answer(ctx, pl.intake(ctx, [PHOTO], "2500 B").code, "set_extra", "no")
    ctx.identifier = lambda photos: Identification(brand="Dr. Brown's", confidence=0.4,
                                                   parts=(Part("Dr. Brown's"),))
    with pytest.raises(pl.FlowError, match="couldn't read a model number"):
        pl.label(ctx, step.code, [PHOTO])
