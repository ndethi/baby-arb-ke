"""Seller (declutter) listings: seller details, consent, fee, purge (ENGINE_SPEC Phase 3).

`#seller 4500 Mary Wanjiku, barely used` creates an L-code and a seller row named
Mary Wanjiku (the name runs to a separator, or over the leading capitalised words).
Before an L-code can be approved the admin adds:
- `seller L-0003 0712 345 678 yes`: the seller's WhatsApp and whether buyers may
  get it (yes/no; "no" means the admin relays messages);
- `fee L-0003 500 QAB12CD34E`: our fee and its M-Pesa code.
`seller L-0003` shows the admin what to tell a buyer. The bot never messages
buyers or sellers itself.

30 days after the sale the seller's name and WhatsApp are deleted (the row,
the listing and the fee stay), per the Kenya Data Protection Act 2019.
Seller details are never logged.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

from sqlmodel import Session, col, select

from baby_arb.marketing.intake import parse_price
from baby_arb.marketing.pipeline import Context, FlowError, get_listing
from baby_arb.posting.tables import Listing, Seller, SellerFee, as_utc

PURGE_AFTER = timedelta(days=30)
YES = frozenset({"yes", "y", "ndio", "sawa", "ok", "consent"})
NO = frozenset({"no", "n", "hapana", "la"})
MPESA_REF = re.compile(r"^[A-Z0-9]{10}$")


def normalize_phone(text: str) -> str | None:
    """A Kenyan mobile number as +254XXXXXXXXX, from 07.., 01.., 2547.. or +2547..; else None."""
    digits = re.sub(r"[^\d+]", "", text)
    digits = digits.removeprefix("+")
    if digits.startswith("254"):
        digits = digits[3:]
    elif digits.startswith("0"):
        digits = digits[1:]
    if re.fullmatch(r"[17]\d{8}", digits):
        return "+254" + digits
    return None


def create_seller(session: Session, name: str | None) -> Seller:
    """A seller row for a new L-code (caller commits)."""
    seller = Seller(name=name)
    session.add(seller)
    session.flush()
    return seller


def seller_of(session: Session, listing: Listing) -> Seller | None:
    """The listing's seller row."""
    return session.get(Seller, listing.seller_id) if listing.seller_id else None


def fee_of(session: Session, code: str) -> SellerFee | None:
    """The fee recorded for a listing."""
    return session.exec(select(SellerFee).where(SellerFee.listing_code == code)
                        .order_by(col(SellerFee.id).desc())).first()


def missing(session: Session, listing: Listing) -> list[str]:
    """What an L-code still needs before approve (empty when ready)."""
    if listing.kind != "seller":
        return []
    seller = seller_of(session, listing)
    gaps = []
    if seller is None or not seller.name:
        gaps.append("seller name")
    if seller is None or not seller.whatsapp:
        gaps.append("seller WhatsApp")
    if seller is None or seller.consent_share is None:
        gaps.append("consent to share it (yes/no)")
    if fee_of(session, listing.code) is None:
        gaps.append("fee and M-Pesa code")
    return gaps


def needs_line(code: str, gaps: list[str]) -> str:
    """The preview / approve message for missing seller details."""
    return (f"Seller listing needs: {', '.join(gaps)}. Send 'seller {code} 0712345678 yes' "
            f"and 'fee {code} 500 QAB12CD34E'.")


def _seller_listing(ctx: Context, code: str) -> tuple[Listing, Seller]:
    listing = get_listing(ctx.session, code)
    if listing.kind != "seller":
        raise FlowError(f"{listing.code} is own stock, not a seller listing.")
    seller = seller_of(ctx.session, listing)
    if seller is None:
        seller = create_seller(ctx.session, None)
        listing.seller_id = seller.id
        ctx.session.add(listing)
    if seller.purged_at is not None:
        raise FlowError(f"{listing.code}'s seller details were deleted after the sale.")
    return listing, seller


def seller_command(ctx: Context, code: str, args: str = "") -> str:
    """`seller L-0003 [name] <phone> <yes|no>` sets details; `seller L-0003` shows them.

    Raises:
        FlowError: not a seller listing, bad phone, or no consent answer.
    """
    listing, seller = _seller_listing(ctx, code)
    if not args.strip():
        ctx.session.commit()
        return describe(ctx.session, listing)
    tokens = args.split()
    consent: bool | None = None
    if tokens and tokens[-1].lower() in YES | NO:
        consent = tokens.pop().lower() in YES
    phone_tokens: list[str] = []
    while tokens and re.fullmatch(r"\+?[\d\s-]+", tokens[-1]):
        phone_tokens.insert(0, tokens.pop())
    phone = normalize_phone("".join(phone_tokens)) if phone_tokens else None
    if phone_tokens and phone is None:
        raise FlowError("That doesn't look like a Kenyan mobile number (e.g. 0712 345 678).")
    if tokens:
        seller.name = " ".join(tokens)
    if phone:
        seller.whatsapp = phone
    if consent is not None:
        seller.consent_share = consent
    if not (tokens or phone or consent is not None):
        raise FlowError(f"Send 'seller {listing.code} 0712345678 yes' (yes/no: may buyers get "
                        "the number?).")
    ctx.session.add(seller)
    ctx.session.commit()
    gaps = missing(ctx.session, listing)
    done = f"✅ {listing.code} seller details saved."
    return done + (" " + needs_line(listing.code, gaps) if gaps else " Ready to approve.")


def fee_command(ctx: Context, code: str, args: str) -> str:
    """`fee L-0003 500 QAB12CD34E`: our fee and its M-Pesa code.

    Raises:
        FlowError: not a seller listing, or a bad amount / M-Pesa code.
    """
    listing, seller = _seller_listing(ctx, code)
    tokens = args.split()
    amount = parse_price(tokens[0]) if tokens else None
    ref = tokens[1].upper() if len(tokens) > 1 else ""
    if amount is None or not MPESA_REF.match(ref):
        raise FlowError(f"Send 'fee {listing.code} <amount> <M-Pesa code>', e.g. "
                        f"'fee {listing.code} 500 QAB12CD34E'.")
    ctx.session.add(SellerFee(listing_code=listing.code, seller_id=seller.id, fee=amount,
                              mpesa_ref=ref, recorded_by=ctx.actor))
    ctx.session.commit()
    gaps = missing(ctx.session, listing)
    done = f"✅ {listing.code} fee KES {amount:,} ({ref}) recorded."
    return done + (" " + needs_line(listing.code, gaps) if gaps else " Ready to approve.")


def describe(session: Session, listing: Listing) -> str:
    """What the admin may tell a buyer about the seller."""
    seller = seller_of(session, listing)
    if seller is None or seller.purged_at is not None:
        return f"{listing.code}: no seller details on file."
    lines = [f"{listing.code} seller: {seller.name or '?'} · {seller.whatsapp or 'no WhatsApp yet'}"]
    if seller.consent_share is True:
        lines.append("Consent: yes. You can give buyers this WhatsApp number.")
    elif seller.consent_share is False:
        lines.append("Consent: no. Don't share the number; pass messages on yourself.")
    else:
        lines.append("Consent not asked yet: don't share the number.")
    fee = fee_of(session, listing.code)
    lines.append(f"Fee: KES {fee.fee:,} ({fee.mpesa_ref})" if fee else "Fee: not recorded")
    return "\n".join(lines)


def schedule_purge(session: Session, listing: Listing, sold_at: datetime | None) -> None:
    """Set (or clear, on `back`) the 30-day purge date for a seller listing's seller."""
    seller = seller_of(session, listing)
    if listing.kind == "seller" and seller is not None:
        seller.purge_after = as_utc(sold_at) + PURGE_AFTER if sold_at else None
        session.add(seller)


def purge_due(session: Session, now: datetime) -> list[str]:
    """Delete name and WhatsApp of sellers whose purge date has passed. Returns 'purged #id'."""
    due = session.exec(select(Seller).where(col(Seller.purge_after).is_not(None),
                                            col(Seller.purged_at).is_(None))).all()
    done = []
    for seller in due:
        if seller.purge_after is not None and as_utc(seller.purge_after) <= as_utc(now):
            seller.name = seller.whatsapp = None
            seller.purged_at = as_utc(now)
            session.add(seller)
            done.append(f"purged seller #{seller.id}")
    if done:
        session.commit()
    return done
