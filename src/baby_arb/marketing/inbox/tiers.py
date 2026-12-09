"""Sort a buyer's new message into a tier and build the suggested reply (Phase 5b).

- **T2, human only:** haggling, payment or delivery problems, complaints, "where?"
  while no pickup line is set, and anything without a clear question. No draft: a
  person answers. Checked first, so "is it available, last price?" stays human.
- **T0, ready answer:** "available?" and "price?" about a LIVE or sold listing, and
  "where?" once PICKUP_LINE is set. Fixed templates from the listing record only:
  the admin's price word for word, never a discount, never a made-up fact.
- **T1, model draft:** any other question about a listing; `drafts.draft_reply` writes
  it from the listing record, and the admin reads it before sending.

Phrasings are English, Swahili and Sheng (tests/test_marketing_inbox_tiers.py). The
rules are deliberately narrow: a miss goes to a human, which is the safe side.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from sqlmodel import Session, col, select

from baby_arb.posting.tables import Listing

Tier = Literal["T0", "T1", "T2"]

SOLD_STATES = frozenset({"SOLD", "COLLECTED", "ARCHIVED"})
SIMILAR = 3

_HAGGLE = re.compile(
    r"\b(?:last price|final price|best price|lowest|discount|negotiab\w*|reduce|lower|cheaper|"
    r"less|offer|deal|punguza|bei ya mwisho|mwisho|pungufu|nitakupa|ninaweza kulipa|"
    r"\d{3,6} (?:inatosha|sawa|ok)\b|can you do|would you take|accept)\b",
    re.IGNORECASE)
_PROBLEM = re.compile(
    r"\b(?:refund|return|broken|damaged|not working|doesn'?t work|complain\w*|scam|fake|"
    r"cheat\w*|haifanyi|imeharibika|imevunjika|rudisha|pesa yangu|my money|mpesa (?:failed|"
    r"error)|didn'?t (?:get|receive|arrive)|haijafika|late|delay\w*)\b",
    re.IGNORECASE)
_AVAILABLE = re.compile(
    r"\b(?:available|availability|still (?:there|have|got|selling)|in stock|is it sold|"
    r"sold out|iko bado|bado iko|bado ipo|ipo bado|inapatikana|"
    r"imeuzwa|still on|bado)\b",
    re.IGNORECASE)
_PRICE = re.compile(
    r"\b(?:price|how much|cost|costs|pesa ngapi|ni ngapi|ngapi|bei|kiasi gani|hii ni how|"
    r"how much is|ni pesa)\b",
    re.IGNORECASE)
_WHERE = re.compile(
    r"\b(?:where|location|located|pick ?up|collect|deliver\w*|wapi|mko wapi|uko wapi|"
    r"mahali|location yenu|send it|ship|rider|boda)\b",
    re.IGNORECASE)


@dataclass(frozen=True)
class Triage:
    """The tier, why, and (T0) the ready reply; T1 drafts come from drafts.py."""

    tier: Tier
    reason: str
    reply: str | None = None


def _kes(amount: int) -> str:
    return f"KES {amount:,}"


def _name(listing: Listing) -> str:
    return f"{listing.code} ({listing.title})" if listing.title else listing.code


def similar(session: Session, listing: Listing) -> list[Listing]:
    """Other LIVE listings to offer when one has sold (newest first)."""
    return list(session.exec(
        select(Listing).where(Listing.status == "LIVE").where(Listing.code != listing.code)
        .where(col(Listing.price).is_not(None)).order_by(col(Listing.created_at).desc())
        .limit(SIMILAR)).all())


def _sold_reply(session: Session, listing: Listing) -> str:
    others = similar(session, listing)
    text = f"Sorry, {listing.code} has been sold."
    if others:
        text += " Still available: " + "; ".join(
            f"{_name(o)} at {_kes(o.price or 0)}" for o in others) + "."
    return text


def triage(session: Session, text: str, code: str | None, pickup_line: str | None) -> Triage:
    """The tier and (T0) reply for the buyer's unanswered message(s) in `text`."""
    t = " ".join(text.split())
    if not t:
        return Triage("T2", "no text (photo or sticker)")
    if _PROBLEM.search(t):
        return Triage("T2", "a problem or complaint")
    if _HAGGLE.search(t):
        return Triage("T2", "haggling")
    asks_available, asks_price = bool(_AVAILABLE.search(t)), bool(_PRICE.search(t))
    asks_where = bool(_WHERE.search(t))
    if asks_where and not pickup_line:
        return Triage("T2", "asks where or delivery, and no pickup line is set yet")

    listing = session.get(Listing, code) if code else None
    if listing is None:
        if asks_available or asks_price:
            return Triage("T0", "asks about an item without its code",
                          "Which item do you mean? Each post has a code like P-0007 in the "
                          "picture; send us the code and we'll check.")
        if asks_where:
            return Triage("T0", "asks where", pickup_line)
        return Triage("T2", "no listing code and no simple question")

    if not (asks_available or asks_price or asks_where):
        return Triage("T1", "a question about the listing")
    if listing.status in SOLD_STATES:
        return Triage("T0", "asks about a sold listing", _sold_reply(session, listing))
    if listing.status != "LIVE" or listing.price is None:
        return Triage("T2", f"listing is {listing.status}, not on sale yet")
    parts: list[str] = []
    if asks_available and asks_price:
        parts.append(f"Yes, {_name(listing)} is still available at {_kes(listing.price)}.")
    elif asks_available:
        parts.append(f"Yes, {_name(listing)} is still available. It's {_kes(listing.price)}.")
    elif asks_price:
        parts.append(f"{_name(listing)} is {_kes(listing.price)}.")
    if asks_where and pickup_line:
        parts.append(pickup_line)
    return Triage("T0", "available, price or where", " ".join(parts))
