"""The Phase 1 drop -> preview -> approve flow, shared by the bot and the CLI.

Each function does one admin step and returns what to show next. Nothing
here talks to Telegram, Meta or a buyer; the bot turns results into
messages. Hard rules enforced here:
- The price is the admin's. It is stored as given and only an admin edit
  changes it; the pricing check only adds a warning.
- BLOCK can never be approved and stops the flow before any render.
- REVIEW (including "recall not checked") renders straight to the preview with
  the reasons as a warning; the admin's "✅ Approve (checked)" is the explicit
  override and is recorded on the verdict (`override_by`). ⏩ Now and ⏭ Skip
  refuse while a review is open.
- A `#test` tag (or `mark_test`) flags a listing as a test so reports and
  later phases can leave it out.
- Phase 2 identify: when the admin gives no item name, the photos are read
  once (identify.py). A confident result fills the title "(auto)"; otherwise
  the bot asks "looks like X, right?". Corrections are logged as drift
  (`correct_model`). With a Brave key the item is then looked up once
  (lookup.py): facts with sources go into captions and the preview, and a
  Kenyan retailer price is offered as the "new from" anchor for the admin to
  accept. Nothing found online is used for the price.
- Model calls go through llm.py (captions, edit parsing) and degrade to
  templates or a question.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from sqlmodel import Session, col, select

from baby_arb.marketing import captions as cap
from baby_arb.marketing import edits as ed
from baby_arb.marketing.calendar import (
    CalendarConfig,
    Slot,
    format_slot_line,
    move_warnings,
    next_free_slot,
    parse_when,
    slot_kind_for,
)
from baby_arb.marketing.identify import CATEGORIES, Identification, identify
from baby_arb.marketing.intake import (
    MAX_PHOTOS,
    MIN_PRICE,
    ParsedLine,
    parse_line,
    parse_price,
    price_warnings,
)
from baby_arb.marketing.llm import complete
from baby_arb.marketing.lookup import LookupResult
from baby_arb.marketing.recall import RecallCheck
from baby_arb.marketing.render import backdrops, seasons
from baby_arb.marketing.render.layout import (
    SCENE_TEMPLATES,
    TEMPLATE_VERSION,
    Layout,
    dump_layout,
    load_layout,
)
from baby_arb.marketing.render.static import ListingView, RenderResult, render_listing
from baby_arb.marketing.states import move_listing, move_schedule
from baby_arb.marketing.tiktok import TIKTOK_VIDEO
from baby_arb.posting.screen import screen
from baby_arb.posting.store import next_code
from baby_arb.posting.tables import (
    EditEvent,
    Listing,
    ListingEvent,
    Photo,
    Render,
    SafetyVerdictRow,
    ScheduleRow,
    as_utc,
    utcnow,
)

Renderer = Callable[[ListingView, dict[int, Path], Layout, Path], RenderResult]
Completer = Callable[..., Any]

ACTIVE_SCHEDULE = ("PROPOSED", "QUEUED", "MISSED")


class FlowError(ValueError):
    """An admin step that cannot happen now (message is shown to the admin)."""


@dataclass
class Need:
    """The flow is waiting for the admin."""

    code: str
    what: Literal["price", "title", "set_extra"]
    message: str


@dataclass
class Blocked:
    """The safety screen blocked the item. Final."""

    code: str
    reasons: list[str]


@dataclass
class Preview:
    """A rendered round ready to send for approval."""

    code: str
    round: int
    assets: list[Path]
    caption_ig: str
    caption_tiktok: str
    slot_line: str
    warnings: list[str] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)
    echo: list[str] = field(default_factory=list)
    needs_check: bool = False  # REVIEW reasons the admin confirms by approving
    is_test: bool = False
    info: list[str] = field(default_factory=list)  # identification and looked-up facts
    price_ref: int | None = None  # a sourced KE "new" price the admin may adopt


@dataclass
class Question:
    """The edit text was not understood; ask this."""

    code: str
    text: str


Step = Need | Blocked | Preview | Question


@dataclass
class Context:
    """Dependencies for a flow step (tests swap the renderer and the model)."""

    session: Session
    cfg: CalendarConfig
    assets_dir: Path
    actor: str
    now: datetime = field(default_factory=utcnow)
    renderer: Renderer = render_listing
    completer: Completer = complete
    # Phase 2: photo identification (default: identify.py through `completer`)
    # and online lookup (None: no Brave key, skipped).
    identifier: Callable[[list[Path]], Identification] | None = None
    lookup: Callable[[str, str | None], LookupResult] | None = None
    # Recall check (brand, model, title) -> RecallCheck; None: not checked (REVIEW).
    recall: Callable[[str | None, str | None, str | None], RecallCheck] | None = None


# --------------------------------------------------------------------------- helpers

def get_listing(session: Session, code: str) -> Listing:
    """Load a listing by code (case-insensitive).

    Raises:
        FlowError: unknown code.
    """
    listing = session.get(Listing, code.upper())
    if listing is None:
        raise FlowError(f"No listing {code.upper()}.")
    return listing


def photos_of(session: Session, code: str) -> dict[int, Path]:
    """Photo number -> path."""
    rows = session.exec(select(Photo).where(Photo.listing_code == code)).all()
    return {r.n: Path(r.path) for r in rows}


def latest_verdict(session: Session, code: str) -> SafetyVerdictRow | None:
    """Most recent safety verdict for a listing."""
    return session.exec(
        select(SafetyVerdictRow)
        .where(SafetyVerdictRow.listing_code == code)
        .order_by(col(SafetyVerdictRow.id).desc())
    ).first()


def active_schedule(session: Session, code: str) -> ScheduleRow | None:
    """The listing's PROPOSED, QUEUED or MISSED schedule row, if any."""
    return session.exec(
        select(ScheduleRow)
        .where(ScheduleRow.listing_code == code, col(ScheduleRow.status).in_(ACTIVE_SCHEDULE))
        .order_by(col(ScheduleRow.id).desc())
    ).first()


NAIROBI = ZoneInfo("Africa/Nairobi")


def _content_kind(listing: Listing) -> str | None:
    return listing.category if listing.kind == "content" else None


def _view(listing: Listing) -> ListingView:
    return ListingView(
        code=listing.code,
        price=listing.price,
        grade=listing.grade,
        age_range=listing.age_range,
        ref_new_price=listing.ref_new_price,
        seller=listing.kind == "seller",
        content=listing.kind == "content",
        chips=image_chips(listing) if listing.kind != "content" else (),
        title=listing.title,
    )


def _caption_input(listing: Listing) -> cap.CaptionInput:
    return cap.CaptionInput(
        code=listing.code,
        price=listing.price,
        title=listing.title,
        grade=listing.grade,
        age_range=listing.age_range,
        notes=listing.condition_note,
        ref_new_price=listing.ref_new_price,
        seller=listing.kind == "seller",
        content_kind=_content_kind(listing),
        facts=caption_facts(listing),
        separately=separately(listing),
        season=load_layout(listing.layout, []).season if listing.kind != "content" else None,
    )


def separately(listing: Listing) -> tuple[tuple[str, int], ...]:
    """A set's other prices (from the admin's line), minus the headline one."""
    pairs = [(str(label), int(amount)) for label, amount
             in details_of(listing).get("price_list") or []]
    if listing.price is not None:
        for i, (_, amount) in enumerate(pairs):
            if amount == listing.price:
                del pairs[i]
                break
    return tuple(pairs)


CAPTION_FACT_MAX = 60
CAPTION_FACTS = 8
# Facts worth a sticker on the photo, in this order.
CHIP_LABELS = ("age", "size", "folded", "weight", "batter", "feature", "material")


def _usable_facts(listing: Listing) -> list[dict[str, str]]:
    """Facts that may appear in posts: an online age range is dropped when the
    admin or the box already gave one (shop pages can disagree with the item)."""
    return [f for f in _facts(listing)
            if not (f["label"].lower().startswith("age") and listing.age_range)]


def caption_facts(listing: Listing) -> tuple[str, ...]:
    """Up to CAPTION_FACTS "Label: value" bullets for captions.

    The preview shows every fact with its source. A value too long for a bullet
    (often cut mid-sentence) uses its checked short form, or is left out.
    """
    out = []
    for fact in _usable_facts(listing):
        value = fact["value"]
        if len(value) > CAPTION_FACT_MAX:
            value = fact.get("short") or ""
        if value:
            out.append(f"{fact['label']}: {value}")
    return tuple(out[:CAPTION_FACTS])


def image_chips(listing: Listing) -> tuple[str, ...]:
    """Up to 3 short facts for the details strip on the image, most useful first."""
    facts = _usable_facts(listing)

    def rank(fact: dict[str, str]) -> int:
        label = fact["label"].lower()
        return next((i for i, key in enumerate(CHIP_LABELS) if key in label), len(CHIP_LABELS))

    chips: list[str] = []
    for fact in sorted(facts, key=rank):
        text = fact.get("short") or (fact["value"] if len(fact["value"]) <= 24 else "")
        if text and text.lower() not in (c.lower() for c in chips):
            chips.append(text)
    return tuple(chips[:3])


def details_of(listing: Listing) -> dict[str, Any]:
    """listings.details as a dict."""
    data: dict[str, Any] = json.loads(listing.details) if listing.details else {}
    return data


def _set_details(listing: Listing, **values: Any) -> None:
    data = details_of(listing)
    data.update(values)
    listing.details = json.dumps(data)


def _facts(listing: Listing) -> list[dict[str, str]]:
    facts: list[dict[str, str]] = (details_of(listing).get("lookup") or {}).get("facts") or []
    return facts


def _price_ref(listing: Listing) -> dict[str, Any] | None:
    ref: dict[str, Any] | None = (details_of(listing).get("lookup") or {}).get("price_ref")
    return ref


def _save_photos(ctx: Context, code: str, photos: list[bytes]) -> None:
    folder = ctx.assets_dir / "raw" / code
    folder.mkdir(parents=True, exist_ok=True)
    for n, data in enumerate(photos, start=1):
        path = folder / f"{n:02d}.jpg"
        path.write_bytes(data)
        ctx.session.add(Photo(listing_code=code, n=n, path=str(path),
                              hash=hashlib.sha256(data).hexdigest(), is_hero=n == 1))


# --------------------------------------------------------------------------- intake

def strip_test_tag(line: str | None) -> tuple[str | None, bool]:
    """Remove a `#test` tag from a caption line; True when it was there."""
    if not line or not re.search(r"(?<!\w)#test\b", line, re.IGNORECASE):
        return line, False
    return " ".join(re.sub(r"(?<!\w)#test\b", " ", line, flags=re.IGNORECASE).split()), True


def strip_season_tag(line: str | None) -> tuple[str | None, str | None]:
    """Remove a season tag (`#xmas`, `#easter`, `#blackfriday`...) from a caption line.

    Returns the line without it and the season name (the last tag wins).
    `#seller` and `#test` are not seasons and stay.
    """
    if not line:
        return line, None
    season: str | None = None
    kept: list[str] = []
    for token in line.split():
        name = seasons.find(token) if token.startswith("#") else None
        if name is None:
            kept.append(token)
        else:
            season = name
    return (" ".join(kept) if season else line), season


def intake(
    ctx: Context, photos: list[bytes], line: str | None, content_kind: str | None = None
) -> Step:
    """Create a listing from an album and its caption line, then advance.

    Args:
        ctx: Flow context.
        photos: 1 to 6 photo files, in album order.
        line: The caption line (own stock, `#seller ...`, or for content
            posts the post's one line).
        content_kind: teaser | tip | behind for `/post` content posts.

    Raises:
        FlowError: no photos or more than six.
    """
    if not photos:
        raise FlowError("Send 1 to 6 photos as one album with the caption line.")
    if len(photos) > MAX_PHOTOS:
        raise FlowError(f"Max {MAX_PHOTOS} photos per listing; got {len(photos)}.")
    line, is_test = strip_test_tag(line)
    line, season = strip_season_tag(line)
    if content_kind is not None:
        code = next_code(ctx.session, "C")
        listing = Listing(code=code, kind="content", status="INTAKE", category=content_kind,
                          title=(line or "").strip() or None, created_by=ctx.actor)
    else:
        parsed: ParsedLine = parse_line(line)
        code = next_code(ctx.session, "L" if parsed.kind == "seller" else "P")
        listing = Listing(
            code=code,
            kind=parsed.kind,
            status="INTAKE",
            grade=parsed.grade,
            age_range=parsed.age_range,
            condition_note=parsed.notes,
            buy_price=parsed.buy_price,
            price=parsed.price,
            price_source="admin" if parsed.price is not None else None,
            ref_new_price=parsed.ref_new_price,
            created_by=ctx.actor,
        )
        if parsed.kind == "seller":
            from baby_arb.marketing.sellers import create_seller  # sellers imports pipeline

            listing.seller_id = create_seller(ctx.session, parsed.seller_name).id
    listing.layout = dump_layout(Layout(photo_order=list(range(1, len(photos) + 1)),
                                        season=season, scene_seed=backdrops.new_seed()))
    listing.is_test = is_test
    if content_kind is None and parsed.price_list:
        _set_details(listing, price_list=[list(p) for p in parsed.price_list])
    ctx.session.add(listing)
    ctx.session.flush()
    _save_photos(ctx, code, photos)
    ctx.session.add(listing)
    ctx.session.commit()
    return advance(ctx, code)


def answer(ctx: Context, code: str, what: str, text: str) -> Step:
    """Record the admin's answer to a Need (price or title), then advance.

    Raises:
        FlowError: the answer is not usable (e.g. no price in the text).
    """
    listing = get_listing(ctx.session, code)
    if listing.status != "INTAKE":
        raise FlowError(f"{listing.code} is past intake ({listing.status}).")
    if what == "set_extra":
        extra = _unlisted_brand(listing)
        if extra is None:
            raise FlowError(f"Nothing to answer for {what}.")
        _set_details(listing, extra_answered=[*details_of(listing).get("extra_answered", []),
                                              extra])
        if text.strip().lower() not in NO_WORDS:
            add_set_item(listing, extra, text.strip())
        ctx.session.add(listing)
        ctx.session.commit()
        return advance(ctx, code)
    if what == "price":
        price = parse_price(text.split()[0]) if text.split() else None
        if price is None or price < MIN_PRICE:
            raise FlowError("Reply with the price only, e.g. 2000 or 2.5k.")
        listing.price, listing.price_source = price, "admin"
    elif what == "title":
        title = " ".join(text.split())
        guess = (details_of(listing).get("identify") or {}).get("title")
        if guess and title.lower().strip(" .!") in YES_WORDS:
            title = guess
        elif len(title) < 3:
            raise FlowError("Reply with the item, e.g. 'Graco FastAction Fold stroller'.")
        elif guess and title.lower() != guess.lower():
            ctx.session.add(EditEvent(listing_code=listing.code, round=listing.round,
                                      raw_text=text, op="correct_model", target="title",
                                      before=guess, after=title, parsed_by="admin"))
            listing.brand = listing.model = None  # the admin's words replace the guess
        listing.title, listing.model_source = title, "admin"
    else:
        raise FlowError(f"Nothing to answer for {what}.")
    ctx.session.add(listing)
    ctx.session.commit()
    return advance(ctx, code)


def override(ctx: Context, code: str) -> Step:
    """Admin's explicit "yes, override" for a REVIEW verdict, then advance.

    Raises:
        FlowError: no REVIEW verdict to override (BLOCK can never be overridden).
    """
    listing = get_listing(ctx.session, code)
    verdict = latest_verdict(ctx.session, listing.code)
    if verdict is None or verdict.verdict != "REVIEW":
        raise FlowError(f"{listing.code} has no review to override.")
    verdict.override_by = ctx.actor
    ctx.session.add(verdict)
    ctx.session.commit()
    return advance(ctx, code)


def brand_from_title(title: str) -> str:
    """The brand at the start of a typed name: "Dr Brown's bottles" -> "Dr. Brown".

    A short first word ("Dr", "Mr", "St") joins the next one; a trailing "'s" goes.
    """
    words = title.split()
    first = words[0]
    if len(first.rstrip(".")) <= 3 and first[:1].isupper() and len(words) > 1:
        first = f"{first.rstrip('.')}. {words[1]}"
    return re.sub(r"['\u2019]s$", "", first)


def _recall_brand(listing: Listing) -> str | None:
    """Brand to check: from the photos, else the start of an admin-typed title."""
    if listing.brand:
        return listing.brand
    if listing.model_source == "admin" and listing.title:
        return brand_from_title(listing.title)
    return None


def identified_parts(listing: Listing) -> list[dict[str, Any]]:
    """Every product the photos showed, unless the admin's own title replaced that reading."""
    found = details_of(listing).get("identify") or {}
    if listing.model_source == "admin" and listing.title != found.get("title"):
        return []  # the admin's words replaced the model's reading
    parts: list[dict[str, Any]] = found.get("parts") or []
    return parts


def set_parts(listing: Listing) -> list[dict[str, Any]]:
    """The products of a set (empty for a single item)."""
    parts = identified_parts(listing)
    return parts if len(parts) > 1 else []


RECALL_ORDER = {"recalled": 3, "possible": 2, "unknown": 1, "clear": 0}


def _recall_status(ctx: Context, listing: Listing) -> str | None:
    """Run the recall check once per brand/model/title (per product for a set).

    The worst result wins. None when no recall check is configured.
    """
    if ctx.recall is None:
        return None
    parts = set_parts(listing)
    label = details_of(listing).get("label") or {}
    keys = ([[pt.get("brand"), pt.get("model_number") or pt.get("model"), pt.get("title")]
             for pt in parts] if parts
            else [[_recall_brand(listing), label.get("model_number") or listing.model,
                   listing.title]])
    saved = details_of(listing).get("recall")
    if not saved or saved.get("key") != keys:
        checks = [ctx.recall(*k).to_json() for k in keys]
        worst = max(checks, key=lambda c: RECALL_ORDER.get(c["status"], 1))
        detail = worst["detail"] if len(checks) == 1 else "; ".join(
            f"{k[2] or k[0] or 'item'}: {c['detail']}" for k, c in zip(keys, checks, strict=True))
        saved = {"status": worst["status"], "detail": detail,
                 "matches": [m for c in checks for m in c["matches"]], "key": keys}
        _set_details(listing, recall=saved)
        ctx.session.add(listing)
    status: str = saved["status"]
    return status


def _screen(ctx: Context, listing: Listing) -> SafetyVerdictRow:
    # Our wording for a category key (e.g. "push walker"), never the model's.
    category = CATEGORIES.get(listing.category or "", listing.category)
    part_words = [CATEGORIES.get(pt.get("category") or "", "") for pt in set_parts(listing)]
    result = screen(listing.title, listing.condition_note, category, *part_words,
                    recall=_recall_status(ctx, listing))
    reasons = [f"recalled ({details_of(listing)['recall']['detail']})" if r == "recalled" else r
               for r in result.reasons]
    row = SafetyVerdictRow(listing_code=listing.code, verdict=result.verdict,
                           reasons=json.dumps(reasons),
                           recall_source=result.recall_source)
    previous = latest_verdict(ctx.session, listing.code)
    if (previous is not None and previous.override_by and result.verdict == "REVIEW"
            and set(result.reasons) <= set(json.loads(previous.reasons))):
        row.override_by = previous.override_by  # nothing new to review
    ctx.session.add(row)
    return row


def review_reasons(verdict: SafetyVerdictRow | None) -> list[str]:
    """Readable reasons of a REVIEW verdict not yet confirmed by an admin."""
    if verdict is None or verdict.verdict != "REVIEW" or verdict.override_by:
        return []
    return [r.replace("_", " ") for r in json.loads(verdict.reasons)]


def advance(ctx: Context, code: str) -> Step:
    """Run every step that needs no admin input; stop at the first that does."""
    listing = get_listing(ctx.session, code)
    if listing.status == "INTAKE":
        if listing.kind != "content":
            if listing.price is None:
                if price_list := details_of(listing).get("price_list"):
                    options = " · ".join(f"{label} {amount:,}" for label, amount in price_list)
                    return Need(code, "price", f"{code}: several prices in the line ({options}). "
                                "Which is the price on the graphic? Reply with the number, e.g. "
                                f"{price_list[-1][1]}. The others go in the caption as "
                                "'also sold separately'.")
                return Need(code, "price", f"{code}: what's the price? Reply with a number, "
                            "e.g. 2000. I never guess prices.")
            if not listing.title:
                need = _identify_once(ctx, listing)
                if need is not None:
                    return need
            if (extra := _unlisted_brand(listing)) is not None:
                return Need(code, "set_extra", f"{code}: I also see {extra} on the photos. Is "
                            "it part of this set? Reply with what it is (e.g. "
                            f"'{extra} bottle warmer'), or 'no'.")
            _lookup_once(ctx, listing)
            verdict = _screen(ctx, listing)
            if verdict.verdict == "BLOCK":
                move_listing(ctx.session, listing, "BLOCKED", "system", verdict.reasons)
                ctx.session.commit()
                return Blocked(code, json.loads(verdict.reasons))
        move_listing(ctx.session, listing, "SCREENED", "system")
        ctx.session.commit()
    if listing.status == "SCREENED":
        return render_round(ctx, listing)
    raise FlowError(f"{code} is {listing.status}; nothing to advance.")


# --------------------------------------------------------------------------- identify

NO_WORDS = frozenset({"no", "n", "nope", "hapana", "skip", "none"})
YES_WORDS = frozenset({"yes", "y", "yep", "yeah", "correct", "right", "ndio", "sawa", "ok"})


def _identify_once(ctx: Context, listing: Listing) -> Need | None:
    """Read the photos once; fill the title if confident, else ask (Need)."""
    found = details_of(listing).get("identify")
    if found is None:
        photos = [p for _, p in sorted(photos_of(ctx.session, listing.code).items())]
        ident = (ctx.identifier(photos) if ctx.identifier is not None
                 else identify(photos, ctx.completer))
        found = {"title": ident.title, "confidence": ident.confidence, "auto": ident.auto,
                 "category": ident.category, "brand": ident.brand, "model": ident.model,
                 "age_range": ident.age_range, "degraded": ident.degraded,
                 "reason": ident.reason,
                 "parts": [{"brand": pt.brand, "model": pt.model, "category": pt.category,
                            "item_name": pt.item_name, "title": pt.title,
                            "model_number": pt.model_number,
                            "manufacture_date": pt.manufacture_date,
                            "printed": [list(f) for f in pt.printed]}
                           for pt in ident.parts],
                 "unlisted_brands": ident.unlisted_brands}
        _set_details(listing, identify=found)
        if not ident.degraded:
            listing.brand, listing.model = ident.brand, ident.model
            listing.category = ident.category
            listing.model_confidence = Decimal(str(round(ident.confidence, 3)))
            if listing.age_range is None and ident.age_range:
                listing.age_range = ident.age_range
        if ident.auto:
            listing.title, listing.model_source = ident.title, "auto"
        ctx.session.add(listing)
        ctx.session.commit()
    if listing.title:
        return None
    guess = found.get("title")
    if guess:
        words = CATEGORIES.get(found.get("category") or "", "")
        kind = f" ({words})" if words and words.lower() not in guess.lower() else ""
        return Need(listing.code, "title", f"{listing.code}: looks like {guess}{kind}, right? "
                    "Reply 'yes', or the brand and model.")
    return Need(listing.code, "title", f"{listing.code}: what is it? Brand and model, e.g. "
                "'Graco FastAction Fold stroller'.")


def _unlisted_brand(listing: Listing) -> str | None:
    """The next brand read on the photos that no product accounts for (not yet answered)."""
    data = details_of(listing)
    answered = {b.lower() for b in data.get("extra_answered") or []}
    for brand in (data.get("identify") or {}).get("unlisted_brands") or []:
        if brand.lower() not in answered:
            return str(brand)
    return None


def add_set_item(listing: Listing, brand: str, text: str) -> None:
    """The admin says the photos also show `text` (by `brand`): add it to the set."""
    data = details_of(listing)
    found = data.get("identify") or {}
    parts = identified_parts(listing) or [{"brand": listing.brand, "model": listing.model,
                                           "category": listing.category,
                                           "item_name": listing.title, "title": listing.title}]
    words = brand.lower().split()
    named = text if all(w in text.lower() for w in words) else f"{brand} {text}"
    parts.append({"brand": brand, "model": None, "category": "other", "item_name": named,
                  "title": named, "printed": []})
    listing.title = " & ".join(str(pt.get("title")) for pt in parts[:3] if pt.get("title"))
    found.update(parts=parts, title=listing.title)
    _set_details(listing, identify=found)


def _photo_facts(listing: Listing) -> list[dict[str, Any]]:
    """Facts printed on the item or box, as the vision model read them (source "photo")."""
    parts = identified_parts(listing)
    prefix = len(parts) > 1
    out = []
    for pt in parts:
        name = pt.get("item_name") or pt.get("title") or ""
        for label, value in pt.get("printed") or []:
            out.append({"label": f"{name}: {label}" if prefix else label, "value": value,
                        "source": "photo", "short": value if len(value) <= 24 else None})
    return out


def _lookup_once(ctx: Context, listing: Listing) -> None:
    """Look the item up online once, when a lookup is configured.

    Only for a specific item: a brand read from the photos, or a name the admin
    typed or confirmed. A generic guess ("Baby activity walker") matched other
    products in a live test and put their specs into the caption.
    """
    if ctx.lookup is None or not listing.title or "lookup" in details_of(listing):
        return
    parts = [pt for pt in set_parts(listing) if pt.get("brand")]
    if not parts and not listing.brand and listing.model_source != "admin":
        _set_details(listing, lookup={"facts": [], "price_ref": None,
                                      "notes": ["no brand visible, so no online lookup"]})
    elif parts and len(set_parts(listing)) > 1:
        merged: dict[str, Any] = {"facts": [], "price_ref": None, "notes": []}
        for pt in parts[:3]:  # one lookup per branded product of the set
            found = ctx.lookup(pt["title"], pt["brand"]).to_json()
            name = pt.get("item_name") or pt["title"]
            merged["facts"] += [{**f, "label": f"{name}: {f['label']}"}
                                for f in found["facts"][:3]]
            merged["notes"] += found["notes"]
        # No single "new in Nairobi" price exists for a set of different things.
        _set_details(listing, lookup=merged)
    else:
        result = ctx.lookup(listing.title, _recall_brand(listing))
        _set_details(listing, lookup=result.to_json())
    photo = _photo_facts(listing)
    if photo:
        found = details_of(listing).get("lookup") or {"facts": [], "price_ref": None, "notes": []}
        have = {f["label"].lower() for f in photo}
        found["facts"] = photo + [f for f in found["facts"] if f["label"].lower() not in have]
        _set_details(listing, lookup=found)
    ctx.session.add(listing)
    ctx.session.commit()


def _info_lines(listing: Listing) -> list[str]:
    lines: list[str] = []
    found = details_of(listing).get("identify") or {}
    if listing.model_source == "auto" and listing.title:
        pct = round(float(found.get("confidence") or 0) * 100)
        lines.append(f"Item: {listing.title} (auto, {pct}%). Wrong? Edit: 'title <item>'.")
    for fact in _facts(listing):
        lines.append(f"{fact['label']}: {fact['value']} ({_host(fact['source'])})")
    for note in (details_of(listing).get("lookup") or {}).get("notes") or []:
        if note.startswith("no brand"):
            lines.append(f"Online lookup skipped: {note}. Edit 'title <brand model>' to add it.")
    if lbl := details_of(listing).get("label"):
        made = f", made {lbl['manufacture_date']}" if lbl.get("manufacture_date") else ""
        lines.append(f"Label: model {lbl['model_number']}{made}.")
    recall = details_of(listing).get("recall")
    if recall:
        mark = {"clear": "\N{WHITE HEAVY CHECK MARK}", "recalled": "\N{NO ENTRY}"}.get(
            recall["status"], "\N{WARNING SIGN}")
        lines.append(f"{mark} Recall: {recall['detail']}.")
    ref = _price_ref(listing)
    if ref and ref.get("amount") != listing.ref_new_price:
        lines.append(f"Seen new at KES {ref['amount']:,} on {_host(ref['url'])}.")
    return lines


def _season_lines(ctx: Context, listing: Listing) -> list[str]:
    """The listing's seasonal look, or the looks in season today (a hint only)."""
    if listing.kind == "content":
        return []
    layout = load_layout(listing.layout, [])
    if layout.season in seasons.THEMES:
        theme = seasons.THEMES[layout.season]
        return [f"{theme.emoji} {theme.label} look is on. Reply 'no season' to this message "
                "to remove it."]
    if layout.template not in SCENE_TEMPLATES:
        return []
    today = ctx.now.astimezone(NAIROBI).date()
    return [f"{seasons.THEMES[n].emoji} In season: reply '{seasons.THEMES[n].label.lower()} look' "
            f"to this message (or tap ✏️ Edit) for the {seasons.THEMES[n].label} graphics. "
            f"Next time, add #{n} to the drop line." for n in seasons.suggest(today)]


def _host(url: str) -> str:
    return (urlparse(url).hostname or url).removeprefix("www.")


def use_price_ref(ctx: Context, code: str) -> Step:
    """Admin adopts the looked-up KE price as the "new in Nairobi from" anchor.

    Raises:
        FlowError: nothing looked up, or the listing is not in preview.
    """
    listing = get_listing(ctx.session, code)
    ref = _price_ref(listing)
    if not ref:
        raise FlowError(f"{listing.code} has no looked-up price.")
    return edit(ctx, listing.code, f"ref {ref['amount']}")


# --------------------------------------------------------------------------- render

def _propose_slot(ctx: Context, listing: Listing) -> tuple[str, Slot | None]:
    row = active_schedule(ctx.session, listing.code)
    if row is not None:
        local = as_utc(row.slot_at).astimezone(ctx.cfg.tz)
        same = [r for r in ctx.session.exec(
            select(ScheduleRow).where(ScheduleRow.kind == row.kind,
                                      ScheduleRow.slot_at == row.slot_at,
                                      col(ScheduleRow.status).in_(("PROPOSED", "QUEUED",
                                                                   "POSTED")))
        ).all()]
        position = sorted(r.id or 0 for r in same).index(row.id or 0) + 1
        spec = ctx.cfg.spec(row.kind) if row.kind in ctx.cfg.slots else None
        label = next((sp.label for sp in ctx.cfg.specials
                      if sp.kind == row.kind and sp.date == local.date()), None)
        current = Slot(row.kind, local, spec.max if spec else len(same), len(same), label)
        return format_slot_line(current, position), current
    kind = slot_kind_for(listing.code, _content_kind(listing))
    slot = next_free_slot(ctx.session, ctx.cfg, kind, ctx.now)
    if slot is None:
        return (f"No free {kind} slot in the next {ctx.cfg.lookahead_days} days: "
                "use 🕒 Move or ⏭ Skip.", None)
    row = ScheduleRow(listing_code=listing.code, kind=kind, slot_at=slot.at,
                      channels=",".join(ctx.cfg.channels), status="PROPOSED",
                      proposed_by="system")
    ctx.session.add(row)
    ctx.session.flush()
    ctx.session.add(ListingEvent(listing_code=listing.code, from_status=None,
                                 to_status="schedule:PROPOSED", actor="system",
                                 note=slot.at.isoformat()))
    return format_slot_line(slot), slot


def render_round(ctx: Context, listing: Listing, echo: list[str] | None = None,
                 extra_issues: list[str] | None = None) -> Preview:
    """Render the next round, propose a slot and move the listing to PREVIEW."""
    if not listing.caption_ig or not listing.caption_tiktok:
        drafted = cap.draft_captions(_caption_input(listing), ctx.completer)
        listing.caption_ig, listing.caption_tiktok = drafted.ig, drafted.tiktok
    photos = photos_of(ctx.session, listing.code)
    layout = load_layout(listing.layout, sorted(photos))
    listing.round += 1
    out_dir = ctx.assets_dir / "ready" / listing.code / f"r{listing.round}"
    if out_dir.exists():
        shutil.rmtree(out_dir)
    result = ctx.renderer(_view(listing), photos, layout, out_dir)
    listing.template_version = TEMPLATE_VERSION
    listing.layout = dump_layout(layout)
    for name, path in result.paths.items():
        ctx.session.add(Render(listing_code=listing.code, round=listing.round, asset=name,
                               path=str(path), template_version=TEMPLATE_VERSION))
    if listing.status == "SCREENED":
        move_listing(ctx.session, listing, "RENDERED", "system")
    slot_line, _ = _propose_slot(ctx, listing)
    move_listing(ctx.session, listing, "PREVIEW", "system", f"round {listing.round}")
    ctx.session.commit()
    return _preview(ctx, listing, list(result.paths.values()), slot_line,
                    result.all_issues + (extra_issues or []), echo or [])


def show(ctx: Context, code: str) -> Preview:
    """Rebuild the latest preview without re-rendering (e.g. after a failed send).

    Raises:
        FlowError: the listing is not in preview.
    """
    listing = get_listing(ctx.session, code)
    if listing.status not in {"PREVIEW", "EDITING"}:
        raise FlowError(f"{listing.code} is {listing.status}; there is no preview to show.")
    slot_line, _ = _propose_slot(ctx, listing)
    ctx.session.commit()
    return _preview(ctx, listing, latest_assets(ctx.session, listing.code), slot_line, [], [])


def _preview(ctx: Context, listing: Listing, assets: list[Path], slot_line: str,
             issues: list[str], echo: list[str]) -> Preview:
    warnings = price_warnings(listing.price, listing.buy_price)
    verdict = latest_verdict(ctx.session, listing.code)
    pending = review_reasons(verdict)
    if pending:
        warnings.append("Check before approving: " + ", ".join(pending)
                        + ". Approve confirms you checked it.")
    if listing.is_test:
        warnings.insert(0, "TEST drop: not a real listing.")
    if needs_label(ctx.session, listing):
        warnings.append(f"Send a photo of the label (model number / date), captioned 'label "
                        f"{listing.code}', so I can check recalls for the exact model.")
    if listing.kind == "seller":
        from baby_arb.marketing.sellers import missing, needs_line

        if gaps := missing(ctx.session, listing):
            warnings.append(needs_line(listing.code, gaps))
    return Preview(
        code=listing.code,
        round=listing.round,
        assets=assets,
        caption_ig=listing.caption_ig or "",
        caption_tiktok=listing.caption_tiktok or "",
        slot_line=slot_line,
        warnings=warnings,
        issues=issues,
        echo=echo,
        needs_check=bool(pending),
        is_test=listing.is_test,
        info=_info_lines(listing) + _season_lines(ctx, listing),
        price_ref=(ref["amount"] if (ref := _price_ref(listing))
                   and ref.get("amount") != listing.ref_new_price else None),
    )


# --------------------------------------------------------------------------- edit

def _state(listing: Listing, photos: list[int]) -> dict[str, Any]:
    return {"code": listing.code, "price": listing.price, "title": listing.title,
            "grade": listing.grade, "age_range": listing.age_range,
            "condition_note": listing.condition_note, "photos": photos,
            "layout": json.loads(listing.layout) if listing.layout else {}}


def edit(ctx: Context, code: str, text: str) -> Step:
    """Apply the admin's plain-words edit and re-render (round N+1).

    Raises:
        FlowError: the listing is not in preview.
    """
    listing = get_listing(ctx.session, code)
    if listing.status not in {"PREVIEW", "EDITING"}:
        raise FlowError(f"{listing.code} is {listing.status}; only previews can be edited.")
    photos = sorted(photos_of(ctx.session, listing.code))
    plan = ed.parse_edit(text, _state(listing, photos), ctx.completer)
    if plan.question or not plan.ops:
        return Question(listing.code, plan.question or "What should change?")
    if listing.status == "PREVIEW":
        move_listing(ctx.session, listing, "EDITING", ctx.actor)

    field_names = ("price", "grade", "age_range", "condition_note", "title", "ref_new_price",
                   "buy_price")
    fields = {k: getattr(listing, k) for k in field_names}
    applied = ed.apply_layout_and_fields(
        plan.ops, fields, load_layout(listing.layout, photos),
        listing.caption_ig or "", listing.caption_tiktok or "",
    )
    for key in field_names:
        setattr(listing, key, applied.fields[key])
    if any(c.op.target == "price" for c in applied.changes if c.op.op == "set_field"):
        listing.price_source = "admin"
    for change in applied.changes:
        if (change.op.op == "set_field" and change.op.target == "title"
                and listing.model_source == "auto"):
            ctx.session.add(EditEvent(listing_code=listing.code, round=listing.round,
                                      raw_text=text, op="correct_model", target="title",
                                      before=change.before, after=change.after,
                                      parsed_by=plan.parsed_by))
    if any(c.op.target == "title" for c in applied.changes if c.op.op == "set_field"):
        listing.model_source = "admin"
    listing.layout = dump_layout(applied.layout)
    listing.caption_ig, listing.caption_tiktok = applied.caption_ig, applied.caption_tiktok
    problems = list(applied.problems)
    if applied.fields_changed or any(c.op.op == "set_season" for c in applied.changes):
        drafted = cap.draft_captions(_caption_input(listing), ctx.completer)
        listing.caption_ig, listing.caption_tiktok = drafted.ig, drafted.tiktok
    for op in plan.ops:
        if op.op == "rewrite_caption" and not str(op.value).startswith(ed.REMOVE_PREFIX):
            for platform in ("ig", "tiktok"):
                if op.target not in (platform, "all"):
                    continue
                attr = f"caption_{platform}"
                before = getattr(listing, attr) or ""
                after, issues = cap.rewrite_caption(before, platform, str(op.value),
                                                    _caption_input(listing), ctx.completer)
                setattr(listing, attr, after)
                problems += [f"{platform} caption kept: {i}" for i in issues]
                applied.changes.append(ed.Change(op, before, after))
    for change in applied.changes:
        ctx.session.add(EditEvent(
            listing_code=listing.code, round=listing.round, raw_text=text, op=change.op.op,
            target=change.op.target, before=change.before, after=change.after,
            parsed_by=plan.parsed_by,
        ))

    if listing.kind != "content" and any(
        c.op.op == "set_field" and c.op.target in {"title", "condition_note"}
        for c in applied.changes
    ):
        verdict = _screen(ctx, listing)
        if verdict.verdict == "BLOCK":
            move_listing(ctx.session, listing, "BLOCKED", "system", verdict.reasons)
            _drop_schedule(ctx, listing.code, "blocked")
            ctx.session.commit()
            return Blocked(listing.code, json.loads(verdict.reasons))
    ctx.session.add(listing)
    ctx.session.flush()
    return render_round(ctx, listing, echo=[ed.describe(o) for o in plan.ops],
                        extra_issues=problems)


# --------------------------------------------------------------------------- decisions

def _drop_schedule(ctx: Context, code: str, note: str) -> None:
    row = active_schedule(ctx.session, code)
    if row is not None:
        move_schedule(ctx.session, row, "SKIPPED", ctx.actor, note)


def _check_approvable(ctx: Context, listing: Listing, checked: bool = False) -> None:
    """Refuse a listing that can't be approved yet.

    Args:
        checked: the admin pressed the labelled "✅ Approve (checked)" (or `mkt approve`
            without --now). Only that clears an open REVIEW; ⏩ Now and ⏭ Skip never
            do, so a possible recall can't go live from a tap that didn't say so.
    """
    if listing.status != "PREVIEW":
        raise FlowError(f"{listing.code} is {listing.status}; only a preview can be approved.")
    if listing.kind == "content":
        return
    if listing.price is None:
        raise FlowError(f"{listing.code} has no price.")
    if listing.kind == "seller":
        from baby_arb.marketing.sellers import missing, needs_line

        if gaps := missing(ctx.session, listing):
            raise FlowError(needs_line(listing.code, gaps))
    verdict = latest_verdict(ctx.session, listing.code)
    if verdict is None:
        raise FlowError(f"{listing.code} has not been safety screened.")
    if verdict.verdict == "BLOCK":
        raise FlowError(f"{listing.code} is BLOCKED and can never be approved.")
    if verdict.verdict == "REVIEW" and not verdict.override_by:
        if not checked:
            reasons = "; ".join(review_reasons(verdict)) or "safety review"
            raise FlowError(f"{listing.code} has an open safety review ({reasons}). "
                            "Check it, then tap ✅ Approve (checked).")
        verdict.override_by = ctx.actor  # the labelled Approve is the explicit override
        ctx.session.add(verdict)


def approve(ctx: Context, code: str, now: bool = False, checked: bool | None = None) -> str:
    """✅ Approve (proposed slot) or ⏩ Now. Returns the confirmation text.

    `checked` (default: True for Approve, False for Now) says the admin pressed a
    button labelled "(checked)", which is what clears an open safety review.

    Raises:
        FlowError: not approvable (BLOCK, un-overridden REVIEW, no slot...).
    """
    listing = get_listing(ctx.session, code)
    _check_approvable(ctx, listing, checked=(not now) if checked is None else checked)
    row = active_schedule(ctx.session, listing.code)
    if now:
        if row is None:
            kind = slot_kind_for(listing.code, _content_kind(listing))
            row = ScheduleRow(listing_code=listing.code, kind=kind, slot_at=ctx.now,
                              channels=",".join(ctx.cfg.channels), status="PROPOSED",
                              proposed_by="admin")
            ctx.session.add(row)
            ctx.session.flush()
        else:
            row.moved_from, row.slot_at, row.proposed_by = row.slot_at, ctx.now, "admin"
    elif row is None:
        raise FlowError(f"{listing.code} has no slot. Use 🕒 Move to pick one, or ⏭ Skip.")
    move_listing(ctx.session, listing, "APPROVED", ctx.actor)
    move_schedule(ctx.session, row, "QUEUED", ctx.actor, "now" if now else None)
    move_listing(ctx.session, listing, "SCHEDULED", ctx.actor)
    ctx.session.commit()
    if now:
        return f"✅ {listing.code} approved for now. Files and captions are on the way."
    local = as_utc(row.slot_at).astimezone(ctx.cfg.tz)
    return f"✅ {listing.code} approved and queued for {local:%a %d %b %H:%M}."


def skip(ctx: Context, code: str, checked: bool = False) -> str:
    """⏭ Skip: keep (or make) the listing APPROVED with no slot.

    From a preview with an open safety review only "⏭ Skip (checked)" (checked=True) works.

    Raises:
        FlowError: wrong status.
    """
    listing = get_listing(ctx.session, code)
    if listing.status == "PREVIEW":
        _check_approvable(ctx, listing, checked=checked)
        _drop_schedule(ctx, listing.code, "skip")
        move_listing(ctx.session, listing, "APPROVED", ctx.actor, "skip: no slot")
    elif listing.status == "SCHEDULED":
        _drop_schedule(ctx, listing.code, "skip")
        move_listing(ctx.session, listing, "APPROVED", ctx.actor, "skip: no slot")
    elif listing.status != "APPROVED":
        raise FlowError(f"{listing.code} is {listing.status}; can't skip.")
    ctx.session.commit()
    return f"⏭ {listing.code} approved with no slot. Use 'move {listing.code} fri 19:00' later."


def reject(ctx: Context, code: str, reason: str | None) -> str:
    """❌ Reject with an optional reason (logged as drift, op=reject).

    Raises:
        FlowError: wrong status.
    """
    listing = get_listing(ctx.session, code)
    if listing.status not in {"INTAKE", "SCREENED", "RENDERED", "PREVIEW", "EDITING"}:
        raise FlowError(f"{listing.code} is {listing.status}; can't reject.")
    _drop_schedule(ctx, listing.code, "rejected")
    move_listing(ctx.session, listing, "REJECTED", ctx.actor, reason)
    ctx.session.add(EditEvent(listing_code=listing.code, round=listing.round,
                              raw_text=reason or "", op="reject", parsed_by="admin"))
    ctx.session.commit()
    return f"❌ {listing.code} rejected." + (f" Reason noted: {reason}" if reason else "")


def move(ctx: Context, code: str, when: str) -> str:
    """🕒 Move to a time ("fri 19:00"). Warns if off-rhythm or over max; allows it.

    Raises:
        FlowError: unreadable time, past time or wrong status.
    """
    listing = get_listing(ctx.session, code)
    if listing.status not in {"PREVIEW", "APPROVED", "SCHEDULED"}:
        raise FlowError(f"{listing.code} is {listing.status}; can't move.")
    try:
        at = parse_when(when, ctx.now, ctx.cfg)
    except ValueError as exc:
        raise FlowError(str(exc)) from exc
    if at <= ctx.now:
        raise FlowError("That time has passed.")
    kind = slot_kind_for(listing.code, _content_kind(listing))
    row = active_schedule(ctx.session, listing.code)
    channels = set(ctx.cfg.channels)
    warnings = move_warnings(ctx.session, ctx.cfg, kind, at, channels,
                             row.id if row is not None else None)
    if row is None:
        status = "QUEUED" if listing.status == "APPROVED" else "PROPOSED"
        row = ScheduleRow(listing_code=listing.code, kind=kind, slot_at=at,
                          channels=",".join(ctx.cfg.channels), status="PROPOSED",
                          proposed_by="admin")
        ctx.session.add(row)
        ctx.session.flush()
        if status == "QUEUED":
            move_schedule(ctx.session, row, "QUEUED", ctx.actor, "move")
            move_listing(ctx.session, listing, "SCHEDULED", ctx.actor)
    else:
        row.moved_from, row.slot_at, row.proposed_by = row.slot_at, at, "admin"
        row.reminded_at = None
        if row.status == "MISSED":
            move_schedule(ctx.session, row, "QUEUED", ctx.actor, "re-slotted")
        else:
            move_schedule(ctx.session, row, row.status, ctx.actor, f"moved to {at.isoformat()}")
    ctx.session.commit()
    text = f"🕒 {listing.code} moved to {at.astimezone(ctx.cfg.tz):%a %d %b %H:%M}."
    if warnings:
        text += "\n⚠️ " + "\n⚠️ ".join(warnings)
    return text


def reslot(ctx: Context, code: str) -> str:
    """Put a MISSED post into the next free slot of its kind.

    Raises:
        FlowError: nothing missed, or no free slot.
    """
    listing = get_listing(ctx.session, code)
    row = active_schedule(ctx.session, listing.code)
    if row is None or row.status != "MISSED":
        raise FlowError(f"{listing.code} has no missed slot.")
    slot = next_free_slot(ctx.session, ctx.cfg, row.kind, ctx.now)
    if slot is None:
        raise FlowError(f"No free {row.kind} slot in {ctx.cfg.lookahead_days} days; use move.")
    row.moved_from, row.slot_at, row.reminded_at = row.slot_at, slot.at, None
    move_schedule(ctx.session, row, "QUEUED", ctx.actor, "re-slotted")
    ctx.session.commit()
    return f"🕒 {listing.code} re-slotted: {format_slot_line(slot)}"


def posted(ctx: Context, code: str) -> str:
    """Mark a hand-posted listing as posted (Phases 1-2): schedule POSTED, listing LIVE.

    Raises:
        FlowError: nothing queued for this listing.
    """
    listing = get_listing(ctx.session, code)
    row = active_schedule(ctx.session, listing.code)
    if row is None or row.status not in {"QUEUED", "MISSED"}:
        raise FlowError(f"{listing.code} has nothing queued to mark posted.")
    move_schedule(ctx.session, row, "POSTED", ctx.actor)
    if listing.status == "APPROVED":
        move_listing(ctx.session, listing, "SCHEDULED", ctx.actor)
    move_listing(ctx.session, listing, "LIVE", ctx.actor)
    listing.live_at = utcnow()
    ctx.session.commit()
    return f"📣 {listing.code} marked posted. It's live."


def make_reel(ctx: Context, code: str) -> Path:
    """The Reel MP4 for the listing's latest round (made once per round, ~20 s).

    Raises:
        FlowError: no rendered TikTok frames.
        ReelError: the video could not be made.
    """
    return reel_for(ctx.session, get_listing(ctx.session, code), ctx.assets_dir)


def reel_for(session: Session, listing: Listing, assets_dir: Path) -> Path:
    """make_reel without a Context (the calendar tick uses it)."""
    return _video_for(session, listing, assets_dir, clean=False)


def tiktok_video_for(session: Session, listing: Listing, assets_dir: Path) -> Path:
    """The TikTok upload: like the Reel, without the logo or the end card.

    TikTok's content-sharing guidelines rule out logos, watermarks and promotional
    text on content shared through its API; "DM to buy" goes in the caption.
    """
    return _video_for(session, listing, assets_dir, clean=True)


def _video_for(session: Session, listing: Listing, assets_dir: Path, clean: bool) -> Path:
    from baby_arb.marketing.render.reel import render_reel
    from baby_arb.marketing.render.static import clean_chrome_path, end_card_path, layer_paths

    asset = TIKTOK_VIDEO if clean else "reel"
    rows = session.exec(select(Render).where(
        Render.listing_code == listing.code, Render.round == listing.round)).all()
    made = next((r for r in rows if r.asset == asset and Path(r.path).is_file()), None)
    if made is not None:
        return Path(made.path)
    stills = sorted((r for r in rows if re.fullmatch(r"tiktok_\d+", r.asset)),
                    key=lambda r: int(r.asset.split("_")[1]))
    if not stills:
        raise FlowError(f"{listing.code} has no TikTok frames to make a video from.")
    shots: list[Path | tuple[Path, Path, Path]] = []
    for r in stills:
        base, chrome, text = layer_paths(Path(r.path))
        if clean:
            chrome = clean_chrome_path(Path(r.path))
        # Studio frames have layers (text slides in over a zooming photo).
        layers = (base, chrome, text)
        shots.append(layers if all(p.is_file() for p in layers) else Path(r.path))
    end = end_card_path(Path(stills[0].path).parent)
    if end.is_file() and not clean:
        shots.append(end)
    name = "tiktok.mp4" if clean else "reel.mp4"
    out = render_reel(shots, assets_dir / "ready" / listing.code / f"r{listing.round}" / name)
    session.add(Render(listing_code=listing.code, round=listing.round, asset=asset,
                       path=str(out), template_version=stills[0].template_version))
    session.commit()
    return out


NOT_IMAGES = frozenset({"reel", TIKTOK_VIDEO})  # videos never go in an image album


# Recalls on these go by model number and date: ask for a photo of the label.
LABEL_CATEGORIES = frozenset({"stroller", "high_chair", "carrier", "bouncer_rocker_swing",
                              "push_walker", "bassinet", "playpen", "monitor"})


def needs_label(session: Session, listing: Listing) -> bool:
    """A label photo would settle the recall check (risky category, electric, or 'possible')."""
    if listing.kind == "content" or (details_of(listing).get("label") or {}).get("model_number"):
        return False
    parts = identified_parts(listing)
    if parts and all(pt.get("model_number") for pt in parts):
        return False
    categories = {listing.category, *(pt.get("category") for pt in parts)}
    verdict = latest_verdict(session, listing.code)
    reasons = json.loads(verdict.reasons) if verdict else []
    recall = (details_of(listing).get("recall") or {}).get("status")
    return bool(categories & LABEL_CATEGORIES) or "battery_or_heating" in reasons \
        or recall == "possible"


def label(ctx: Context, code: str, photos: list[bytes]) -> Step:
    """A photo of the item's label: read the model number and date, re-check recalls.

    Raises:
        FlowError: wrong status, or no model number could be read.
    """
    listing = get_listing(ctx.session, code)
    if listing.status not in {"PREVIEW", "EDITING"}:
        raise FlowError(f"{listing.code} is {listing.status}; send the label while it's in "
                        "preview.")
    folder = ctx.assets_dir / "raw" / listing.code
    folder.mkdir(parents=True, exist_ok=True)
    paths = []
    for data in photos[:2]:
        path = folder / f"label_{len(list(folder.glob('label_*'))) + 1:02d}.jpg"
        path.write_bytes(data)
        paths.append(path)
    ident = ctx.identifier(paths) if ctx.identifier is not None else identify(paths,
                                                                             ctx.completer)
    found = next((pt for pt in ident.parts if pt.model_number), None)
    number = found.model_number if found else None
    if ident.degraded or not number:
        raise FlowError(f"{listing.code}: I couldn't read a model number on that photo. Send a "
                        "closer, sharp photo of the label or sticker, captioned "
                        f"'label {listing.code}'.")
    brand = (found.brand if found else None) or ident.brand
    entry = {"brand": brand, "model_number": number,
             "manufacture_date": found.manufacture_date if found else None}
    parts = set_parts(listing)
    if parts:  # put it on the product with that brand (else the first without a number)
        target = next((pt for pt in parts if brand and pt.get("brand")
                       and _same_brand(pt["brand"], brand)), None) or next(
            (pt for pt in parts if not pt.get("model_number")), parts[0])
        target["model_number"] = number
        target["manufacture_date"] = entry["manufacture_date"]
        found_all = details_of(listing).get("identify") or {}
        found_all["parts"] = parts
        _set_details(listing, identify=found_all)
    _set_details(listing, label=entry)
    verdict = _screen(ctx, listing)
    if verdict.verdict == "BLOCK":
        if listing.status == "PREVIEW":
            move_listing(ctx.session, listing, "EDITING", ctx.actor, "label photo")
        move_listing(ctx.session, listing, "BLOCKED", "system", verdict.reasons)
        _drop_schedule(ctx, listing.code, "blocked")
        ctx.session.commit()
        return Blocked(listing.code, json.loads(verdict.reasons))
    ctx.session.add(listing)
    ctx.session.commit()
    return show(ctx, listing.code)


def _same_brand(a: str, b: str) -> bool:
    na, nb = re.sub(r"[^a-z0-9]", "", a.lower()), re.sub(r"[^a-z0-9]", "", b.lower())
    return bool(na and nb) and (na in nb or nb in na)


def latest_assets(session: Session, code: str) -> list[Path]:
    """Image asset paths of the listing's latest round, feed first."""
    listing = get_listing(session, code)
    rows = session.exec(
        select(Render).where(Render.listing_code == listing.code, Render.round == listing.round)
        .order_by(col(Render.id))
    ).all()
    return [Path(r.path) for r in rows if r.asset not in NOT_IMAGES]


CLOSABLE = ("INTAKE", "SCREENED", "RENDERED", "PREVIEW", "EDITING", "APPROVED", "SCHEDULED")


def mark_test(ctx: Context, code: str) -> str:
    """Flag a listing as a test and close it if it has not gone live.

    Not logged as drift: a test is not an admin judgement on the content.

    Raises:
        FlowError: unknown code.
    """
    listing = get_listing(ctx.session, code)
    listing.is_test = True
    closed = ""
    if listing.status in CLOSABLE:
        row = active_schedule(ctx.session, listing.code)
        if row is not None:
            move_schedule(ctx.session, row, "SKIPPED", ctx.actor, "test drop")
        listing.status, before = "REJECTED", listing.status
        ctx.session.add(ListingEvent(listing_code=listing.code, from_status=before,
                                     to_status="REJECTED", actor=ctx.actor, note="test drop"))
        closed = " and closed"
    ctx.session.add(listing)
    ctx.session.commit()
    return f"🧪 {listing.code} marked as a test{closed}."
