"""Sold / collected / back / stock, the SOLD graphic and the Facebook SOLD line."""

from __future__ import annotations

from datetime import timedelta

import pytest
from baby_arb.marketing import inventory as inv
from baby_arb.marketing import pipeline as pl
from baby_arb.marketing.publish import MetaError
from baby_arb.marketing.tick import tick
from baby_arb.posting.tables import Listing, Render, Sale, ScheduleRow
from PIL import Image
from sqlmodel import Session, select

from tests.test_marketing_pipeline import CFG, model
from tests.test_marketing_publish import FakeMeta, _approved, fake_renderer
from tests.test_marketing_tick import OPS, THU_SLOT, WED, FakeNotifier


class EditingMeta(FakeMeta):
    def __init__(self, fail_edit: bool = False):
        super().__init__()
        self.edits: list[tuple[str, str]] = []
        self.fail_edit = fail_edit

    def edit_facebook_caption(self, post_id, message):
        if self.fail_edit:
            raise MetaError("edit refused")
        self.edits.append((post_id, message))


@pytest.fixture
def no_digests(monkeypatch):
    monkeypatch.setattr("baby_arb.marketing.tick.DIGESTS", ())


def _ctx(session, tmp_path, now=THU_SLOT):
    return pl.Context(session=session, cfg=CFG, assets_dir=tmp_path / "a", actor="111",
                      now=now, renderer=fake_renderer, completer=model())


def _live(session, tmp_path, meta):
    code = _approved(session, tmp_path, WED)
    tick(session, CFG, FakeNotifier(), OPS, THU_SLOT + timedelta(minutes=1), meta=meta,
         assets_dir=tmp_path / "a")
    assert session.get(Listing, code).status == "LIVE"
    return code


def test_parse_sold_args():
    assert inv.parse_sold_args("1,800 whatsapp group") == (1800, "whatsapp group")
    assert inv.parse_sold_args("Instagram") == (None, "instagram")
    assert inv.parse_sold_args("") == (None, None)


def test_sold_records_listed_price_and_makes_graphic(db_engine, tmp_path, no_digests):
    with Session(db_engine) as s:
        meta = EditingMeta()
        code = _live(s, tmp_path, meta)
        reply = inv.sold(_ctx(s, tmp_path), code)
        listing = s.get(Listing, code)
        assert listing.status == "SOLD" and listing.sold_at is not None
        sale = s.exec(select(Sale)).one()
        assert (sale.price, sale.price_source, sale.status) == (2000, "listing", "SOLD")
        assert "That's the listed price" in reply.text
        assert "Instagram can't be edited" in reply.text and "instagram.com/p/ig1" in reply.text
        assert reply.image is not None and Image.open(reply.image).format == "JPEG"
        assert s.exec(select(Render).where(Render.asset == "sold")).one().path == str(
            reply.image)
        flat = [d for row in reply.buttons for _, d in row]
        assert flat == [f"a:soldfb:{code}", f"a:collected:{code}", f"a:back:{code}"]


def test_admin_price_and_channel_and_correction(db_engine, tmp_path, no_digests):
    with Session(db_engine) as s:
        code = _live(s, tmp_path, EditingMeta())
        reply = inv.sold(_ctx(s, tmp_path), code, "1800 whatsapp")
        assert reply.text.startswith(f"💰 {code} sold for KES 1,800 via whatsapp")
        assert "listed price" not in reply.text
        reply = inv.sold(_ctx(s, tmp_path), code, "1700")
        assert "updated: KES 1,700 via whatsapp" in reply.text
        sale = s.exec(select(Sale)).one()
        assert (sale.price, sale.price_source) == (1700, "admin")
        assert s.get(Listing, code).price == 2000  # the listing's price is never changed


def test_facebook_sold_line_and_back_restores_it(db_engine, tmp_path, no_digests):
    with Session(db_engine) as s:
        meta = EditingMeta()
        code = _live(s, tmp_path, meta)
        ctx = _ctx(s, tmp_path)
        inv.sold(ctx, code)
        assert "marked SOLD on Facebook" in inv.mark_facebook_sold(ctx, meta, code)
        caption = s.get(Listing, code).caption_ig
        assert meta.edits == [("fb1", "SOLD · " + caption)]
        assert "already marked" in inv.mark_facebook_sold(ctx, meta, code)
        text = inv.back(ctx, code, meta)
        assert "back on sale, live again" in text
        assert meta.edits[-1] == ("fb1", caption)
        assert s.get(Listing, code).status == "LIVE"
        assert s.exec(select(Sale)).one().status == "CANCELLED"


def test_failed_facebook_restore_says_do_it_by_hand(db_engine, tmp_path, no_digests):
    with Session(db_engine) as s:
        meta = EditingMeta()
        code = _live(s, tmp_path, meta)
        ctx = _ctx(s, tmp_path)
        inv.sold(ctx, code)
        inv.mark_facebook_sold(ctx, meta, code)
        assert "by hand: https://facebook.com/fb1" in inv.back(ctx, code,
                                                               EditingMeta(fail_edit=True))


def test_collected_closes_the_sale(db_engine, tmp_path, no_digests):
    with Session(db_engine) as s:
        code = _live(s, tmp_path, EditingMeta())
        ctx = _ctx(s, tmp_path)
        inv.sold(ctx, code, "1800")
        assert "Sale closed at KES 1,800" in inv.collected(ctx, code)
        sale = s.exec(select(Sale)).one()
        assert sale.status == "COLLECTED" and sale.collected_at is not None
        with pytest.raises(pl.FlowError):
            inv.back(ctx, code)


def test_sold_before_its_slot_and_back(db_engine, tmp_path):
    with Session(db_engine) as s:
        code = _approved(s, tmp_path, WED)
        ctx = _ctx(s, tmp_path, WED)
        reply = inv.sold(ctx, code, "2000 whatsapp")
        assert "soldfb" not in str(reply.buttons)
        assert s.exec(select(ScheduleRow)).one().status == "SKIPPED"
        assert "approved with no slot" in inv.back(ctx, code)
        assert s.get(Listing, code).status == "APPROVED"


def test_only_live_or_approved_items_sell(db_engine, tmp_path):
    with Session(db_engine) as s:
        ctx = _ctx(s, tmp_path, WED)
        step = pl.intake(ctx, [b"\xff\xd8\xff\xe0x"], "2000 B")
        with pytest.raises(pl.FlowError, match="only live or approved"):
            inv.sold(ctx, step.code)


def test_stock_lists_live_sold_and_queued(db_engine, tmp_path, no_digests):
    with Session(db_engine) as s:
        assert inv.stock(s, THU_SLOT) == "No stock live, sold or queued."
        live = _live(s, tmp_path, EditingMeta())
        text = inv.stock(s, THU_SLOT + timedelta(days=3, hours=1))
        assert f"• {live} Graco Modes stroller · KES 2,000 · 3d live" in text
        inv.sold(_ctx(s, tmp_path), live, "1800")
        text = inv.stock(s, THU_SLOT + timedelta(days=4, hours=1))
        assert "Sold, awaiting collection (1)" in text and "KES 1,800" in text
