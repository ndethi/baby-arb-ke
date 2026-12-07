"""T1 drafts: a short reply written by the model from the listing record (Phase 5b).

The admin reads every draft before sending. The model sees the buyer's question and
the listing's own fields, nothing else, and is told to state only those facts, never
to change the price or offer a discount, and to say "we'll check" otherwise. Calls go
through `llm.complete` (daily cap); when it degrades there is simply no draft.
"""

from __future__ import annotations

import re
from collections.abc import Callable

from baby_arb.marketing.llm import LLMResult
from baby_arb.posting.tables import Listing

Completer = Callable[..., LLMResult]
MAX_CHARS = 600
MAX_QUESTION_CHARS = 800
_MONEY = re.compile(r"(?:KES|KSH|Ksh|ksh|kes|sh\.?|shillings?)\s*([\d,]{2,9})|([\d,]{3,9})\s*(?:/=|bob|shillings?)")

SYSTEM = (
    "You draft a reply for the staff of babyReShop KE, a small second-hand baby goods shop "
    "in Nairobi. Staff read your draft before sending it to the buyer on Instagram or "
    "Facebook.\n"
    "Rules: use only the facts listed under LISTING. Never change the price, never offer "
    "a discount, a hold or a delivery deal. If the answer is not in the facts, say we'll "
    "check and get back to them. Reply in the buyer's language (English or Swahili), in "
    "one to three short, friendly sentences, no emojis, no hashtags. Output only the reply."
)


def facts(listing: Listing) -> str:
    """The listing fields the model may use, one per line."""
    rows = [("code", listing.code), ("item", listing.title),
            ("price", f"KES {listing.price:,}" if listing.price is not None else None),
            ("condition grade (A best, C fair)", listing.grade),
            ("age range", listing.age_range), ("condition note", listing.condition_note),
            ("status", listing.status)]
    return "\n".join(f"- {k}: {v}" for k, v in rows if v)


def draft_reply(listing: Listing, question: str, completer: Completer) -> str | None:
    """A draft answer to `question` about `listing`, or None (model unavailable/empty)."""
    q = " ".join(question.split())[:MAX_QUESTION_CHARS]
    result = completer("dm_draft", [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": f"LISTING\n{facts(listing)}\n\nBUYER\n{q}"},
    ], max_tokens=220, temperature=0.3)
    if result.degraded or not result.text:
        return None
    text = result.text.strip().strip('"').strip()[:MAX_CHARS]
    if not text or _wrong_money(text, listing.price):
        return None  # the admin's price is never changed, not even in a draft
    return text


def _wrong_money(text: str, price: int | None) -> bool:
    """True when the draft names an amount other than the listing's price."""
    for m in _MONEY.finditer(text):
        raw = (m.group(1) or m.group(2) or "").replace(",", "")
        if raw.isdigit() and int(raw) != price:
            return True
    return False
