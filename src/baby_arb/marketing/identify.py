"""Identify an item from its photos (ENGINE_SPEC Phase 2, Model ID).

One vision call through llm.py returns brand, model, a category from a fixed
list, an age range, the text it could read and a confidence score.

- Brand and model are taken only from text visible in the photos; anything
  else is left empty (the online lookup may fill specs later, with sources).
- The category comes from CATEGORIES so the safety screen sees our own words,
  never the model's: a "baby walker" the model calls a push walker is screened
  as "push walker", and a seated walker as "seated walker" (BLOCK).
- Confidence of AUTO_THRESHOLD or more fills the listing ("(auto)" on the
  preview); below it the bot asks the admin to confirm. Prices are never read
  from photos.
"""

from __future__ import annotations

import base64
import io
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps
from pydantic import BaseModel, Field, ValidationError, field_validator

from baby_arb.marketing.llm import LLMResult, complete

AUTO_THRESHOLD = 0.8
MAX_PHOTOS = 6  # every photo of an album: sets need all of them
MAX_PARTS = 4  # products in one set
MAX_SIDE = 1024

# category key -> words the safety screen and captions see
CATEGORIES: dict[str, str] = {
    "stroller": "stroller",
    "car_seat": "car seat",
    "carrier": "baby carrier",
    "cot_or_crib": "cot",
    "bassinet": "bassinet",
    "high_chair": "high chair",
    "bouncer_rocker_swing": "bouncer",
    "push_walker": "push walker",
    "seated_walker": "seated walker",
    "activity_toy": "activity toy",
    "play_mat_or_gym": "play mat",
    "playpen": "playpen",
    "bath": "baby bath",
    "feeding": "feeding",
    "monitor": "baby monitor",
    "clothing": "baby clothing",
    "bedding": "baby bedding",
    "other": "baby item",
}

PROMPT = """You identify pre-loved baby items for a Nairobi resale shop.
The photos show one item, or a set of items sold together. Return ONE JSON object only:
{"items": [{"brand": str|null, "model": str|null, "category": <one key>,
            "item_name": str, "age_range": str|null, "confidence": number 0..1}],
 "visible_text": [str]}
One entry per distinct product (several identical bottles = one entry, e.g.
item_name "bottles (x3)"), most important first, at most 4 entries.

Rules:
- brand and model: ONLY from text you can read on the item, box or labels. If not
  readable, null. Never guess a brand from the look of the item.
- category: exactly one of: """ + ", ".join(CATEGORIES) + """.
  push_walker = the child stands and pushes it from behind; seated_walker = the
  child sits inside a frame or ring on wheels. If unsure which, use seated_walker.
- item_name: a short plain name, e.g. "Music Walker", "FastAction Fold stroller".
- age_range: only if printed (e.g. "6m+", "0-36m"), else null.
- confidence: how sure you are of brand + model + category together.
- Never mention prices."""


class _Raw(BaseModel):
    """One product as the model describes it."""

    brand: str | None = None
    model: str | None = None
    category: str = "other"
    item_name: str | None = None
    age_range: str | None = None
    visible_text: list[str] = Field(default_factory=list)
    confidence: float = 0.0

    @field_validator("category")
    @classmethod
    def _known(cls, value: str) -> str:
        key = value.strip().lower().replace(" ", "_").replace("-", "_")
        return key if key in CATEGORIES else "other"

    @field_validator("confidence")
    @classmethod
    def _clamp(cls, value: float) -> float:
        return max(0.0, min(1.0, float(value)))


@dataclass(frozen=True)
class Part:
    """One product of a set."""

    brand: str | None = None
    model: str | None = None
    category: str = "other"
    item_name: str | None = None
    confidence: float = 0.0

    @property
    def title(self) -> str | None:
        """E.g. "Dr. Brown's Options+ bottles"."""
        return _title(self.brand, self.model, self.item_name)


@dataclass(frozen=True)
class Identification:
    """What the photos show. `degraded` when the model could not be used.

    The top-level fields describe the first (main) product; `parts` lists every
    product when the photos show a set.
    """

    brand: str | None = None
    model: str | None = None
    category: str = "other"
    item_name: str | None = None
    age_range: str | None = None
    visible_text: list[str] = field(default_factory=list)
    confidence: float = 0.0
    degraded: bool = False
    reason: str | None = None
    parts: tuple[Part, ...] = ()

    @property
    def is_set(self) -> bool:
        """More than one distinct product."""
        return len(self.parts) > 1

    @property
    def auto(self) -> bool:
        """Confident enough to fill the listing without asking."""
        return not self.degraded and self.confidence >= AUTO_THRESHOLD and bool(self.title)

    @property
    def title(self) -> str | None:
        """E.g. "Huanger Music Walker", or "A & B" for a set; None when nothing usable."""
        if self.is_set:
            titles = [t for t in (p.title for p in self.parts) if t]
            return " & ".join(titles[:3]) or None
        return _title(self.brand, self.model, self.item_name)

    @property
    def category_words(self) -> str:
        """Our wording for the category (what the safety screen sees)."""
        return CATEGORIES.get(self.category, "baby item")


def _title(brand: str | None, model: str | None, item_name: str | None) -> str | None:
    tidy = _tidy_brand(brand) if brand else None
    name = (model or item_name or "").strip() or None
    if tidy and name and tidy.lower() in name.lower():
        return name
    return " ".join(x for x in (tidy, name) if x) or None


def _objects(text: str) -> list[dict[str, Any]]:
    """Every JSON object in a reply (models sometimes send one per item, or add prose)."""
    decoder, out, i = json.JSONDecoder(), [], text.find("{")
    while i != -1:
        try:
            obj, end = decoder.raw_decode(text, i)
        except ValueError:
            i = text.find("{", i + 1)
            continue
        if isinstance(obj, dict):
            out.append(obj)
        i = text.find("{", end)
    return out


def _tidy_brand(brand: str) -> str:
    brand = brand.strip()
    return brand.title() if brand.isupper() and len(brand) > 3 else brand


def encode_photo(path: Path) -> str:
    """Downscaled JPEG data URI (EXIF rotation applied) to keep tokens low."""
    with Image.open(path) as im:
        img = ImageOps.exif_transpose(im).convert("RGB")
        img.thumbnail((MAX_SIDE, MAX_SIDE))
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=85)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


Completer = Callable[..., LLMResult]


def identify(photos: Sequence[Path], completer: Completer = complete) -> Identification:
    """Identify the item from up to MAX_PHOTOS photos. Never raises."""
    if not photos:
        return Identification(degraded=True, reason="no photos")
    try:
        images = [encode_photo(p) for p in list(photos)[:MAX_PHOTOS]]
    except OSError as exc:
        return Identification(degraded=True, reason=f"unreadable photo: {exc}")
    content: list[dict[str, Any]] = [{"type": "text", "text": PROMPT}]
    content += [{"type": "image_url", "image_url": {"url": uri}} for uri in images]
    result = completer("identify", [{"role": "user", "content": content}],
                       max_tokens=700, temperature=0.0)
    if result.degraded or not result.text:
        return Identification(degraded=True, reason=result.reason or "no reply")
    objects = _objects(result.text)
    entries: list[dict[str, Any]] = []
    visible: list[str] = []
    for obj in objects:  # {"items": [...]}, one flat object, or several flat objects
        items = obj.get("items")
        entries += [e for e in items if isinstance(e, dict)] if isinstance(items, list) else [obj]
        visible += [t for t in obj.get("visible_text") or [] if isinstance(t, str)]
    try:
        raws = [_Raw.model_validate(e) for e in entries[:MAX_PARTS]]
    except ValidationError as exc:
        return Identification(degraded=True, reason=f"unreadable model reply: {str(exc)[:120]}")
    raws = [r for r in raws if r.brand or r.model or r.item_name]
    if not raws:
        return Identification(degraded=True, reason="unreadable model reply: no item found")
    parts = tuple(Part(brand=(r.brand or "").strip() or None, model=(r.model or "").strip() or None,
                       category=r.category, item_name=(r.item_name or "").strip() or None,
                       confidence=r.confidence) for r in raws)
    main = raws[0]
    return Identification(
        brand=parts[0].brand, model=parts[0].model, category=parts[0].category,
        item_name=parts[0].item_name,
        age_range=(main.age_range or "").strip() or None,
        visible_text=visible[:20],
        confidence=min(p.confidence for p in parts),
        parts=parts,
    )
