"""Seller (declutter) listings: details, consent, fee, approve gate, publish, purge."""

from __future__ import annotations

from datetime import timedelta

import pytest
from baby_arb.marketing import inventory as inv
from baby_arb.marketing import pipeline as pl
from baby_arb.marketing import sellers
from baby_arb.marketing.tick import tick
from baby_arb.posting.tables import Listing, Seller, SellerFee
from sqlmodel import Session, select

from tests.test_marketing_pipeline import CFG, model
from tests.test_marketing_publish import FakeMeta, _jpeg, fake_renderer
from tests.test_marketing_tick import OPS, THU_SLOT, WED, FakeNotifier

# Synthetic seller data only.
PHONE = "0712 345 678"


@pytest.fixture
def ctx(db_engine, tmp_path):
    with Session(db_engine) as session:
        yield pl.Context(session=session, cfg=CFG, assets_dir=tmp_path / "a", actor="111",
                         now=WED, renderer=fake_renderer, completer=model())


def _seller_preview(ctx):
    step = pl.intake(ctx, [_jpeg()], "#seller 4500 Mary barely used")
    if isinstance(step, pl.Need):
        step = pl.answer(ctx, step.code, "title", "Wooden stacking rings")
    assert isinstance(step, pl.Preview) and step.code.startswith("L-")
    return step


@pytest.mark.parametrize(("raw", "expected"), [
    ("0712 345 678", "+254712345678"), ("+254 712-345-678", "+254712345678"),
    ("254112345678", "+254112345678"), ("0112345678", "+254112345678"),
    ("12345", None), ("0812345678", None),
])
def test_normalize_phone(raw, expected):
    assert sellers.normalize_phone(raw) == expected


def test_intake_keeps_the_seller_name_and_preview_says_whats_missing(ctx):
    step = _seller_preview(ctx)
    listing = ctx.session.get(Listing, step.code)
    assert ctx.session.get(Seller, listing.seller_id).name == "Mary"
    assert any("Seller listing needs: seller WhatsApp" in w for w in step.warnings)


def test_approve_waits_for_whatsapp_consent_and_fee(ctx):
    code = _seller_preview(ctx).code
    with pytest.raises(pl.FlowError, match="seller WhatsApp, consent"):
        pl.approve(ctx, code)
    text = sellers.seller_command(ctx, code, f"{PHONE} yes")
    assert "Seller listing needs: fee and M-Pesa code" in text
    with pytest.raises(pl.FlowError, match="fee and M-Pesa code"):
        pl.approve(ctx, code)
    assert sellers.fee_command(ctx, code, "500 qab12cd34e").endswith("Ready to approve.")
    assert "approved and queued" in pl.approve(ctx, code)
    fee = ctx.session.exec(select(SellerFee)).one()
    assert (fee.fee, fee.mpesa_ref) == (500, "QAB12CD34E")


def test_seller_command_parsing_and_errors(ctx):
    code = _seller_preview(ctx).code
    sellers.seller_command(ctx, code, f"Mary Wanjiku {PHONE} no")
    seller = ctx.session.get(Seller, ctx.session.get(Listing, code).seller_id)
    assert (seller.name, seller.whatsapp, seller.consent_share) == (
        "Mary Wanjiku", "+254712345678", False)
    text = sellers.seller_command(ctx, code)
    assert "Consent: no. Don't share the number" in text and "Fee: not recorded" in text
    with pytest.raises(pl.FlowError, match="Kenyan mobile"):
        sellers.seller_command(ctx, code, "12345 yes")
    with pytest.raises(pl.FlowError, match="M-Pesa code"):
        sellers.fee_command(ctx, code, "500 notacode")
    own = pl.intake(ctx, [_jpeg()], "2000 B")
    with pytest.raises(pl.FlowError, match="own stock"):
        sellers.seller_command(ctx, own.code, f"{PHONE} yes")


def test_seller_listing_publishes_sells_and_is_purged_after_30_days(ctx, monkeypatch):
    monkeypatch.setattr("baby_arb.marketing.tick.DIGESTS", ())
    code = _seller_preview(ctx).code
    sellers.seller_command(ctx, code, f"{PHONE} yes")
    sellers.fee_command(ctx, code, "500 QAB12CD34E")
    pl.approve(ctx, code)
    meta = FakeMeta()
    at = THU_SLOT.replace(day=28, hour=12, minute=31)  # Fri 12:30 listing slot
    done = tick(ctx.session, CFG, FakeNotifier(), OPS, at + timedelta(days=7), meta=meta,
                assets_dir=ctx.assets_dir)
    assert done == [f"published {code}"]
    sold_at = at + timedelta(days=8)
    ctx.now = sold_at
    inv.sold(ctx, code, "4500")
    seller = ctx.session.get(Seller, ctx.session.get(Listing, code).seller_id)
    assert seller.purge_after is not None
    note = FakeNotifier()
    assert tick(ctx.session, CFG, note, OPS, sold_at + timedelta(days=29)) == []
    done = tick(ctx.session, CFG, note, OPS, sold_at + timedelta(days=30, minutes=1))
    assert done[0] == f"purged seller #{seller.id}"
    ctx.session.refresh(seller)
    assert (seller.name, seller.whatsapp) == (None, None) and seller.purged_at is not None
    assert ctx.session.exec(select(SellerFee)).one().mpesa_ref == "QAB12CD34E"  # kept
    assert "no seller details on file" in sellers.describe(ctx.session,
                                                           ctx.session.get(Listing, code))


def test_back_cancels_the_purge(ctx):
    code = _seller_preview(ctx).code
    sellers.seller_command(ctx, code, f"{PHONE} yes")
    sellers.fee_command(ctx, code, "500 QAB12CD34E")
    pl.approve(ctx, code)
    inv.sold(ctx, code)
    seller = ctx.session.get(Seller, ctx.session.get(Listing, code).seller_id)
    assert seller.purge_after is not None
    inv.back(ctx, code)
    assert seller.purge_after is None
