"""Sets: several products in one album, price lists, brands from typed names, bottles."""

from __future__ import annotations

import json

import pytest
from baby_arb.marketing import pipeline as pl
from baby_arb.marketing.identify import Identification, Part, identify
from baby_arb.marketing.intake import parse_line
from baby_arb.marketing.llm import LLMResult
from baby_arb.marketing.recall import RecallCheck
from baby_arb.posting.screen import screen
from baby_arb.posting.tables import Listing
from PIL import Image
from sqlmodel import Session

from tests.test_marketing_pipeline import CFG, NOW, PHOTO, fake_renderer, model

LINE = "1 bottle 700 All bottles 2500 Warmer 3000 Whole Set 5000 Used but clean, one bottle no cap"


def _reply(text):
    def completer(purpose, messages, **kw):
        return LLMResult(text, False)
    return completer


@pytest.fixture
def photo(tmp_path):
    path = tmp_path / "p.jpg"
    Image.new("RGB", (800, 600), (200, 180, 160)).save(path)
    return path


BOTTLES = {"brand": "Dr. Brown's", "model": "Options+", "category": "feeding",
           "item_name": "bottles (x3)", "confidence": 0.9}
WARMER = {"brand": "Tommee Tippee", "model": None, "category": "feeding",
          "item_name": "bottle warmer", "confidence": 0.85}


@pytest.mark.parametrize("reply", [
    json.dumps({"items": [BOTTLES, WARMER], "visible_text": ["Dr. Brown's"]}),
    json.dumps(BOTTLES) + "\n" + json.dumps(WARMER),  # one object per item (seen live)
    "Here you go:\n" + json.dumps({"items": [BOTTLES, WARMER]}) + "\nHope that helps!",
])
def test_sets_are_read_from_any_reply_shape(photo, reply):
    ident = identify([photo], _reply(reply))
    assert not ident.degraded and ident.is_set
    assert ident.title == "Dr. Brown's Options+ & Tommee Tippee bottle warmer"
    assert ident.brand == "Dr. Brown's" and ident.confidence == 0.85


def test_all_photos_are_sent(tmp_path):
    seen = []

    def completer(purpose, messages, **kw):
        seen.append(sum(1 for p in messages[0]["content"] if p["type"] == "image_url"))
        return LLMResult(json.dumps(BOTTLES), False)

    paths = []
    for i in range(6):
        path = tmp_path / f"{i}.jpg"
        Image.new("RGB", (100, 100)).save(path)
        paths.append(path)
    identify(paths, completer)
    assert seen == [6]


def test_price_list_line():
    parsed = parse_line(LINE)
    assert parsed.price is None
    assert parsed.price_list == (("1 bottle", 700), ("All bottles", 2500), ("Warmer", 3000),
                                 ("Whole Set", 5000))
    assert parsed.notes == "Used but clean, one bottle no cap"


@pytest.mark.parametrize(("line", "price"), [("1 B used", None), ("99 B", None),
                                             ("2500 B 6-12m", 2500),
                                             ("1800 B bought for 600 fits 2 bottles", 1800)])
def test_tiny_numbers_are_never_prices(line, price):
    assert parse_line(line).price == price


@pytest.mark.parametrize(("title", "brand"), [
    ("Dr Brown's bottle set", "Dr. Brown"), ("Dr. Brown's Options+", "Dr. Brown"),
    ("Graco Modes stroller", "Graco"), ("Tommee Tippee warmer", "Tommee")])
def test_brand_from_typed_name(title, brand):
    assert pl.brand_from_title(title) == brand


def test_bottles_need_a_check_not_a_block():
    result = screen("Dr. Brown's bottles x3")
    assert result.verdict == "REVIEW" and "bottle" in result.reasons


# --------------------------------------------------------------------------- the drop flow

SET = Identification(brand="Dr. Brown's", model="Options+", category="feeding",
                     item_name="bottles (x3)", confidence=0.85,
                     parts=(Part("Dr. Brown's", "Options+", "feeding", "bottles (x3)", 0.9),
                            Part("Tommee Tippee", None, "feeding", "bottle warmer", 0.85)))


@pytest.fixture
def ctx(db_engine, tmp_path):
    checked, looked = [], []

    def recall(brand, model_name, title):
        checked.append(brand)
        if brand == "Tommee Tippee":
            return RecallCheck("possible", "may match CPSC recall 16199: warmers")
        return RecallCheck("clear", f"no CPSC recalls for {brand}")

    def lookup(title, brand):
        from baby_arb.marketing.lookup import Fact, LookupResult
        looked.append(brand)
        return LookupResult(facts=[Fact("Material", "BPA free", "https://x.example/a", None)])

    with Session(db_engine) as session:
        context = pl.Context(session=session, cfg=CFG, assets_dir=tmp_path / "a", actor="111",
                             now=NOW, renderer=fake_renderer, completer=model(),
                             identifier=lambda photos: SET, recall=recall, lookup=lookup)
        context.checked, context.looked = checked, looked
        yield context


def test_set_asks_for_the_headline_price_then_lists_the_rest(ctx):
    step = pl.intake(ctx, [PHOTO], LINE)
    assert isinstance(step, pl.Need) and step.what == "price"
    assert "Whole Set 5,000" in step.message and "never" not in step.message
    step = pl.answer(ctx, step.code, "price", "5000")
    assert isinstance(step, pl.Preview)
    listing = ctx.session.get(Listing, step.code)
    assert listing.price == 5000 and listing.title.startswith("Dr. Brown's Options+ &")
    assert ("Also sold separately: 1 bottle KES 700 · All bottles KES 2,500 · "
            "Warmer KES 3,000.") in step.caption_ig
    assert "KES 5,000" in step.caption_ig.splitlines()[0]


def test_set_recall_checks_every_product_and_the_worst_wins(ctx):
    step = pl.intake(ctx, [PHOTO], "5000 B")
    assert ctx.checked == ["Dr. Brown's", "Tommee Tippee"]
    assert ctx.looked == ["Dr. Brown's", "Tommee Tippee"]
    assert step.needs_check  # bottle REVIEW + possible recall on the warmer
    assert any("Recall:" in i and "16199" in i for i in step.info)
    assert any(i.startswith("bottle warmer: Material") for i in step.info)


def test_price_answer_below_100_is_refused(ctx):
    step = pl.intake(ctx, [PHOTO], LINE)
    with pytest.raises(pl.FlowError):
        pl.answer(ctx, step.code, "price", "1")
