"""Seasonal looks: themes, tags in the drop line, edits, captions and renders."""

from __future__ import annotations

import re
from datetime import date, timedelta

import pytest
from baby_arb.marketing import captions as cap
from baby_arb.marketing import edits as ed
from baby_arb.marketing import pipeline as pl
from baby_arb.marketing.render import seasons
from baby_arb.marketing.render.layout import Layout, load_layout
from PIL import Image, ImageChops

from tests.test_marketing_pipeline import PHOTO, ctx  # noqa: F401
from tests.test_marketing_render import TITLED, _photos, browser  # noqa: F401

# --------------------------------------------------------------------------- themes


@pytest.mark.parametrize("name", seasons.SEASONS)
def test_theme_never_promises_a_price_or_discount(name):
    theme = seasons.THEMES[name]
    for text in (theme.badge, theme.caption_line):
        assert not re.search(r"\d|%|\b(?:off|discount|save|cheaper|was|now only)\b", text, re.I)
    assert re.fullmatch(r"#[a-z]+", theme.hashtag)


@pytest.mark.parametrize("name", seasons.SEASONS)
def test_theme_colours_stay_readable(name):
    theme = seasons.THEMES[name]
    assert seasons.ink_on(theme.tag) == "#1b2130"  # dark price text on the tag
    assert seasons.ink_on(theme.cta) == "#ffffff"  # white text on the DM pill


@pytest.mark.parametrize("name", seasons.SEASONS)
def test_every_season_can_be_asked_for_by_its_label(name):
    label = seasons.THEMES[name].label.lower()
    assert ed.parse_rules(f"{label} look") == [ed.EditOp(op="set_season", value=name)]
    assert seasons.find(f"#{name}") == name


def test_easter_and_suggestions_follow_the_calendar():
    assert seasons.easter_sunday(2026) == date(2026, 4, 5)
    assert seasons.easter_sunday(2027) == date(2027, 3, 28)
    assert seasons.suggest(date(2026, 12, 3)) == ["xmas"]
    assert seasons.suggest(date(2026, 11, 25)) == ["black_friday"]
    assert seasons.suggest(date(2027, 5, 1)) == ["mothers_day", "back_to_school"]
    assert seasons.suggest(date(2026, 12, 12)) == ["xmas", "kenya"]
    assert seasons.suggest(date(2026, 7, 15)) == []
    assert all("eid" not in seasons.suggest(date(2027, 1, 1) + timedelta(days=d))
               for d in range(365))  # moves with the moon: tag it


def test_decorations_stay_on_the_edges_and_off_the_header():
    header = ((40, 160, 420, 260),)
    deco = seasons.decorations("xmas", 1080, 1920, 250, False, avoid=header)
    assert deco == seasons.decorations("xmas", 1080, 1920, 250, False, avoid=header)
    assert deco
    for d in deco:
        on_top = d.y <= 250
        on_side = d.x <= 40 or d.x >= 1040
        assert on_top or on_side, d
        assert not (40 - d.size / 2 < d.x < 420 + d.size / 2
                    and 160 - d.size / 2 < d.y < 260 + d.size / 2)
    assert all(d.y <= 150 for d in seasons.decorations("easter", 1080, 1350, 150, True))


# --------------------------------------------------------------------------- the drop line


@pytest.mark.parametrize(("line", "expected"), [
    ("2500 B #xmas 0-6m", ("2500 B 0-6m", "xmas")),
    ("#seller 2000 Mary #Easter", ("#seller 2000 Mary", "easter")),
    ("#test 2000 B #blackfriday", ("#test 2000 B", "black_friday")),
    ("2000 B #test", ("2000 B #test", None)),
    ("2000 #mothersday #christmas", ("2000", "xmas")),
    (None, (None, None)),
])
def test_season_tag_is_read_and_removed_from_the_line(line, expected):
    assert pl.strip_season_tag(line) == expected


def test_drop_with_a_season_tag_gets_the_look_and_caption(ctx):  # noqa: F811
    step = pl.intake(ctx, [PHOTO], "2000 B 0-36m #xmas")
    if isinstance(step, pl.Need):
        step = pl.answer(ctx, step.code, "title", "Graco FastAction Fold stroller")
    assert isinstance(step, pl.Preview)
    listing = pl.get_listing(ctx.session, step.code)
    assert load_layout(listing.layout, [1]).season == "xmas"
    assert listing.price == 2000 and listing.grade == "B"  # the tag is not part of the line
    assert "#christmasgifts" in step.caption_ig and "#christmasgifts" in step.caption_tiktok
    assert any("Christmas look is on" in line for line in step.info)


def test_in_season_hint_and_edit_on_and_off(ctx):  # noqa: F811
    step = pl.intake(ctx, [PHOTO], "2000 B 0-36m")
    if isinstance(step, pl.Need):
        step = pl.answer(ctx, step.code, "title", "Graco FastAction Fold stroller")
    assert any("reply 'black friday look'" in line for line in step.info)  # NOW is 25 Nov
    step = pl.edit(ctx, step.code, "black friday look")
    assert step.echo == ["use the Black Friday look"]
    assert "#blackfriday" in step.caption_ig
    listing = pl.get_listing(ctx.session, step.code)
    assert listing.price == 2000
    step = pl.edit(ctx, step.code, "no season")
    assert "#blackfriday" not in step.caption_ig
    assert load_layout(pl.get_listing(ctx.session, step.code).layout, [1]).season is None


# --------------------------------------------------------------------------- edits


def test_season_edit_validation_and_apply():
    state = {"layout": {"template": "classic"}}
    assert "studio" in ed.validate_op(ed.EditOp(op="set_season", value="xmas"), "xmas look",
                                      state)[0]
    assert ed.validate_op(ed.EditOp(op="set_season", value="off"), "no season", state) == []
    assert "unknown season" in ed.validate_op(ed.EditOp(op="set_season", value="diwali"), "",
                                              {})[0]
    applied = ed.apply_layout_and_fields([ed.EditOp(op="set_season", value="easter")], {},
                                         Layout(), "", "")
    assert applied.layout.season == "easter"
    assert applied.changes[0].before is None and applied.changes[0].after == "easter"


@pytest.mark.parametrize(("text", "season"), [
    ("christmas offer", "xmas"), ("use the easter theme", "easter"), ("#xmas", "xmas"),
    ("season: black friday", "black_friday"), ("make it christmas edition", "xmas"),
    ("plain look", "off"), ("remove the seasonal look", "off"), ("season off", "off"),
])
def test_season_phrasings(text, season):
    assert ed.parse_rules(text) == [ed.EditOp(op="set_season", value=season)]


def test_unrelated_edits_are_not_seasons():
    assert ed.parse_rules("price bigger")[0].op == "resize"
    assert ed.parse_rules("use the studio template")[0].op == "set_template"


# --------------------------------------------------------------------------- captions


def test_template_caption_has_season_line_and_valid_hashtags():
    item = cap.CaptionInput(code="P-0001", price=2000, title="Graco stroller", grade="B",
                            age_range="0-36m", season="xmas")
    drafted = cap.template_captions(item)
    assert "🎄 A Christmas gift that's ready to use." in drafted.ig
    assert drafted.ig.count("#christmasgifts") == 1
    assert cap.validate_caption(drafted.ig, item, "ig") == []
    assert cap.validate_caption(drafted.tiktok, item, "tiktok") == []


def test_season_hashtag_replaces_a_house_tag_when_full():
    item = cap.CaptionInput(code="P-0001", price=2000, season="easter")
    text = "Stroller\n\n#babyreshopke #nairobimums #prelovedbaby #a #b"
    out = cap.with_season(text, item, "ig")
    assert "#easterkenya" in out and "#babyreshopke" in out
    assert len(re.findall(r"#\w+", out)) == 5


# --------------------------------------------------------------------------- render


def test_seasonal_studio_render_is_clean_and_clean_video_drops_the_ribbon(browser, tmp_path):  # noqa: F811
    from baby_arb.marketing.render.static import clean_chrome_path, layer_paths, render_listing

    layout = Layout(template="studio", photo_order=[1, 2, 3], season="xmas")
    result = render_listing(TITLED, _photos(tmp_path / "p"), layout, tmp_path / "out",
                            browser=browser)
    assert result.all_issues == []
    frame = result.paths["tiktok_1"]
    chrome = Image.open(layer_paths(frame)[1])
    clean = Image.open(clean_chrome_path(frame))
    assert ImageChops.difference(chrome, clean).getbbox() is not None  # logo + ribbon gone
    plain = render_listing(TITLED, _photos(tmp_path / "p2"),
                           Layout(template="studio", photo_order=[1, 2, 3]),
                           tmp_path / "out2", browser=browser)
    assert ImageChops.difference(Image.open(result.paths["feed"]).convert("RGB"),
                                 Image.open(plain.paths["feed"]).convert("RGB")).getbbox()


def test_season_is_ignored_by_the_classic_template(browser, tmp_path):  # noqa: F811
    from baby_arb.marketing.render.static import render_listing

    layout = Layout(template="classic", photo_order=[1, 2, 3], season="xmas")
    result = render_listing(TITLED, _photos(tmp_path / "p"), layout, tmp_path / "out",
                            browser=browser)
    assert result.all_issues == []
