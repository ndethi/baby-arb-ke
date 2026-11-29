"""Sold, collected, back and stock (ENGINE_SPEC Phase 3, "Sold and inventory").

- `sold P-0007 [price] [channel]` (or the 💰 Sold button): LIVE -> SOLD, a `sales`
  row, and a SOLD version of the feed graphic for a story. The price is the
  admin's figure; without one the listed price is recorded and the reply says so.
  Sending `sold` again on a sold item corrects its price or channel.
- Facebook: one tap adds a "SOLD" first line to the Page post (API edit).
  Instagram's API can't edit captions, so the bot says to edit it by hand.
- `collected P-0007`: SOLD -> COLLECTED. `back P-0007`: the sale fell through,
  so the listing is LIVE again (APPROVED if it never went live) and the Facebook
  caption is restored.
- `/stock`: what's live with days since posting, and what's sold awaiting collection.

No buyer details are stored.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from sqlmodel import Session, col, select

from baby_arb.marketing.intake import parse_price
from baby_arb.marketing.pipeline import Context, FlowError, active_schedule, get_listing
from baby_arb.marketing.publish import MetaClient, MetaError
from baby_arb.marketing.sellers import schedule_purge
from baby_arb.marketing.states import move_listing, move_schedule
from baby_arb.posting.tables import Listing, Publication, Render, Sale, as_utc

SOLD_PREFIX = "SOLD · "
SOLD_FOOTER = "More preloved finds on @babyreshopke"
CTA_BAR = 0.105  # the template's call-to-action bar: 140 of 1350 px
Buttons = list[list[tuple[str, str]]]


@dataclass
class InventoryReply:
    """Text (with optional buttons) and an optional image for the bot to send."""

    text: str
    image: Path | None = None
    buttons: Buttons = field(default_factory=list)


def _open_sale(session: Session, code: str) -> Sale | None:
    return session.exec(select(Sale).where(Sale.listing_code == code, Sale.status == "SOLD")
                        .order_by(col(Sale.id).desc())).first()


def _fb_post(session: Session, code: str) -> Publication | None:
    return session.exec(select(Publication).where(
        Publication.listing_code == code, Publication.platform == "facebook",
        Publication.status == "LIVE").order_by(col(Publication.id).desc())).first()


def _ig_post(session: Session, code: str) -> Publication | None:
    return session.exec(select(Publication).where(
        Publication.listing_code == code, Publication.platform == "instagram",
        Publication.status == "LIVE").order_by(col(Publication.id).desc())).first()


def parse_sold_args(text: str) -> tuple[int | None, str | None]:
    """'1800 whatsapp' -> (1800, 'whatsapp'); 'instagram' -> (None, 'instagram')."""
    tokens = text.split()
    price = parse_price(tokens[0]) if tokens else None
    rest = tokens[1:] if price is not None else tokens
    return price, (" ".join(rest).lower() or None)


def sold_graphic(feed: Path, out: Path) -> Path:
    """The feed graphic, dimmed, with a SOLD band across the middle."""
    out.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(feed) as src:
        im = src.convert("RGB")
    w, h = im.size
    im = Image.blend(im, Image.new("RGB", im.size, (255, 255, 255)), 0.35)
    draw = ImageDraw.Draw(im)
    band = int(h * 0.16)
    top = (h - band) // 2
    draw.rectangle([0, top, w, top + band], fill=(200, 30, 45))
    font = ImageFont.load_default(size=int(band * 0.62))
    box = draw.textbbox((0, 0), "SOLD", font=font)
    tw, th = box[2] - box[0], box[3] - box[1]
    draw.text(((w - tw) / 2 - box[0], top + (band - th) / 2 - box[1]), "SOLD",
              fill=(255, 255, 255), font=font)
    # Cover the "DM P-000N to buy" bar at the bottom: the item is no longer for sale.
    bar = int(h * CTA_BAR)
    draw.rectangle([0, h - bar, w, h], fill=(70, 78, 90))
    small = ImageFont.load_default(size=int(bar * 0.34))
    box = draw.textbbox((0, 0), SOLD_FOOTER, font=small)
    draw.text(((w - (box[2] - box[0])) / 2 - box[0],
               h - bar + (bar - (box[3] - box[1])) / 2 - box[1]),
              SOLD_FOOTER, fill=(255, 255, 255), font=small)
    im.save(out, "JPEG", quality=90)
    return out


def _render_sold(ctx: Context, listing: Listing) -> Path | None:
    feed = ctx.session.exec(select(Render).where(
        Render.listing_code == listing.code, Render.round == listing.round,
        Render.asset == "feed")).first()
    if feed is None or not Path(feed.path).is_file():
        return None
    out = sold_graphic(Path(feed.path),
                       ctx.assets_dir / "ready" / listing.code / "sold" / "feed_sold.jpg")
    ctx.session.add(Render(listing_code=listing.code, round=listing.round, asset="sold",
                           path=str(out), template_version=feed.template_version))
    return out


def sold(ctx: Context, code: str, args: str = "") -> InventoryReply:
    """Mark sold (or correct an open sale's price/channel).

    Raises:
        FlowError: the listing isn't live or approved.
    """
    listing = get_listing(ctx.session, code)
    price, channel = parse_sold_args(args)
    sale = _open_sale(ctx.session, listing.code)
    if listing.status == "SOLD" and sale is not None:
        if price is None and channel is None:
            return InventoryReply(f"{listing.code} is already sold (KES {sale.price:,}).")
        if price is not None:
            sale.price, sale.price_source = price, "admin"
        if channel is not None:
            sale.channel = channel
        ctx.session.add(sale)
        ctx.session.commit()
        return InventoryReply(f"✏️ {listing.code} sale updated: KES {sale.price:,}"
                              + (f" via {sale.channel}" if sale.channel else "") + ".")
    if listing.status not in {"LIVE", "SCHEDULED", "APPROVED"}:
        raise FlowError(f"{listing.code} is {listing.status}; only live or approved items "
                        "can be sold.")
    if price is None and listing.price is None:
        raise FlowError(f"{listing.code} has no price. Send 'sold {listing.code} <price>'.")
    if listing.status == "SCHEDULED":
        row = active_schedule(ctx.session, listing.code)
        if row is not None:
            move_schedule(ctx.session, row, "SKIPPED", ctx.actor, "sold before its slot")
    move_listing(ctx.session, listing, "SOLD", ctx.actor, args or None)
    listing.sold_at = as_utc(ctx.now)  # listings columns keep no timezone: store UTC
    sale = Sale(listing_code=listing.code, price=price if price is not None else listing.price,
                price_source="admin" if price is not None else "listing", channel=channel,
                status="SOLD", sold_by=ctx.actor, sold_at=ctx.now)
    ctx.session.add(sale)
    schedule_purge(ctx.session, listing, listing.sold_at)  # seller details: 30 days
    image = _render_sold(ctx, listing)
    ctx.session.commit()
    lines = [f"💰 {listing.code} sold for KES {sale.price:,}"
             + (f" via {channel}" if channel else "") + "."]
    if sale.price_source == "listing":
        lines.append(f"That's the listed price. Different? 'sold {listing.code} 1800 whatsapp'.")
    buttons: Buttons = []
    if _fb_post(ctx.session, listing.code) is not None:
        buttons.append([("🏷 Mark SOLD on Facebook", f"a:soldfb:{listing.code}")])
    ig = _ig_post(ctx.session, listing.code)
    if ig is not None:
        lines.append(f"Instagram can't be edited by the bot: add 'SOLD' to the caption by hand "
                     f"({ig.url}).")
    if image is not None:
        lines.append("The SOLD graphic is above, for a story.")
    buttons.append([("📦 Collected", f"a:collected:{listing.code}"),
                    ("↩ Back on sale", f"a:back:{listing.code}")])
    return InventoryReply("\n".join(lines), image, buttons)


def mark_facebook_sold(ctx: Context, meta: MetaClient | None, code: str) -> str:
    """Add the SOLD line to the Page post's text.

    Raises:
        FlowError: not sold, no Facebook post, or publishing is off.
    """
    listing = get_listing(ctx.session, code)
    sale, post = _open_sale(ctx.session, listing.code), _fb_post(ctx.session, listing.code)
    if sale is None or post is None or not post.post_id:
        raise FlowError(f"{listing.code} has no sold Facebook post to mark.")
    if meta is None:
        raise FlowError("Publishing is off (META_PUBLISH_ENABLED), so I can't edit Facebook.")
    if sale.fb_marked:
        return f"{listing.code} is already marked SOLD on Facebook."
    try:
        meta.edit_facebook_caption(post.post_id, SOLD_PREFIX + (listing.caption_ig or ""))
    except MetaError as exc:
        raise FlowError(f"Facebook edit failed ({exc}). Edit it by hand: {post.url}") from None
    sale.fb_marked = True
    ctx.session.add(sale)
    ctx.session.commit()
    return f"🏷 {listing.code} marked SOLD on Facebook."


def collected(ctx: Context, code: str) -> str:
    """The buyer has the item: SOLD -> COLLECTED.

    Raises:
        FlowError: not sold.
    """
    listing = get_listing(ctx.session, code)
    sale = _open_sale(ctx.session, listing.code)
    if listing.status != "SOLD" or sale is None:
        raise FlowError(f"{listing.code} is {listing.status}; nothing to collect.")
    move_listing(ctx.session, listing, "COLLECTED", ctx.actor)
    sale.status, sale.collected_at = "COLLECTED", ctx.now
    ctx.session.add(sale)
    ctx.session.commit()
    return f"📦 {listing.code} collected. Sale closed at KES {sale.price:,}."


def back(ctx: Context, code: str, meta: MetaClient | None = None) -> str:
    """The sale fell through: back on sale, Facebook caption restored.

    Raises:
        FlowError: not sold.
    """
    listing = get_listing(ctx.session, code)
    sale = _open_sale(ctx.session, listing.code)
    if listing.status != "SOLD" or sale is None:
        raise FlowError(f"{listing.code} is {listing.status}; nothing to put back.")
    to = "LIVE" if listing.live_at is not None else "APPROVED"
    move_listing(ctx.session, listing, to, ctx.actor, "sale fell through")
    listing.sold_at = None
    schedule_purge(ctx.session, listing, None)
    sale.status = "CANCELLED"
    note = ""
    post = _fb_post(ctx.session, listing.code)
    if sale.fb_marked and post is not None and post.post_id:
        try:
            if meta is None:
                raise MetaError("publishing is off")
            meta.edit_facebook_caption(post.post_id, listing.caption_ig or "")
            sale.fb_marked = False
        except MetaError:
            note = f"\nRemove 'SOLD' from the Facebook caption by hand: {post.url}"
    ctx.session.add(sale)
    ctx.session.commit()
    where = "live again" if to == "LIVE" else "approved with no slot (🕒 Move to schedule it)"
    ig = _ig_post(ctx.session, listing.code)
    if ig is not None:
        note += f"\nIf you edited the Instagram caption, take 'SOLD' out: {ig.url}"
    return f"↩ {listing.code} is back on sale, {where}.{note}"


def stock(session: Session, now: datetime) -> str:
    """Live listings with days since posting, then sold items awaiting collection."""
    live = session.exec(select(Listing).where(Listing.status == "LIVE",
                                              Listing.is_test == False)  # noqa: E712
                        .order_by(col(Listing.live_at))).all()
    sold_rows = session.exec(select(Listing).where(Listing.status == "SOLD",
                                                   Listing.is_test == False)  # noqa: E712
                             .order_by(col(Listing.sold_at))).all()
    queued = session.exec(select(Listing).where(Listing.status == "SCHEDULED",
                                                Listing.is_test == False)).all()  # noqa: E712
    if not live and not sold_rows and not queued:
        return "No stock live, sold or queued."
    lines = []
    if live:
        lines.append(f"Live ({len(live)}):")
        for item in live:
            days = (now - as_utc(item.live_at)).days if item.live_at else 0
            lines.append(f"• {item.code} {item.title or ''} · KES {item.price or 0:,} · "
                         f"{days}d live")
    if sold_rows:
        lines.append(f"Sold, awaiting collection ({len(sold_rows)}):")
        for item in sold_rows:
            sale = _open_sale(session, item.code)
            days = (now - as_utc(item.sold_at)).days if item.sold_at else 0
            price = f"KES {sale.price:,}" if sale else "?"
            lines.append(f"• {item.code} {item.title or ''} · {price} · sold {days}d ago")
    if queued:
        lines.append(f"Queued to post: {', '.join(i.code for i in queued)}")
    return "\n".join(lines)
