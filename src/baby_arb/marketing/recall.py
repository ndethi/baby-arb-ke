"""Recall check against the US CPSC recall database (SaferProducts REST API).

Minimal by design (ENGINE_SPEC Phase 2, "Recall check"):
- Query recalls by brand (title and manufacturer search), merge by recall number.
- A recall whose title, product names or model numbers contain every word of the
  item's model name -> "recalled" (BLOCK).
- Every word of the item's title (brand and filler removed) matches -> "possible"
  (REVIEW: generic words like "high chair" are too loose to block on).
- Two or more words of a multi-word model name match -> "possible" (REVIEW), so a
  recall for "FastAction Fold" isn't "clear" for a "FastAction Fold Click Connect".
- Recalls for the brand that name neither -> "clear", with the count shown.
- No brand, or CPSC unreachable -> "unknown" (REVIEW, needs an admin override).

No model calls; the CPSC API is free and needs no key.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx
import structlog

log = structlog.get_logger(__name__)

CPSC_URL = "https://www.saferproducts.gov/RestWebServices/Recall"
TIMEOUT = 30.0

Status = Literal["clear", "recalled", "possible", "unknown"]

# Words that say what kind of thing it is, not which one.
FILLER = frozenset({
    "the", "and", "with", "for", "of", "in", "a", "an", "baby", "babies", "infant", "kids",
    "toddler", "new", "used", "set", "edition", "model", "series",
})

Fetch = Callable[[str], "list[dict[str, Any]] | None"]


@dataclass(frozen=True)
class RecallCheck:
    """Outcome of one recall lookup."""

    status: Status
    detail: str
    matches: list[dict[str, str]] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        """Plain dict for listings.details."""
        return {"status": self.status, "detail": self.detail, "matches": self.matches}


def _words(text: str | None) -> set[str]:
    out = set()
    for w in re.findall(r"[a-z0-9]+", (text or "").lower()):
        if len(w) > 3 and w.endswith("s"):
            w = w[:-1]  # strollers -> stroller
        if w not in FILLER and len(w) > 1:
            out.add(w)
    return out


def _recall_words(recall: dict[str, Any]) -> set[str]:
    parts = [recall.get("Title") or ""]
    for product in recall.get("Products") or []:
        parts += [product.get("Name") or "", product.get("Model") or ""]
    return _words(" ".join(parts))


def _summary(recall: dict[str, Any]) -> dict[str, str]:
    return {"number": str(recall.get("RecallNumber") or ""),
            "date": str(recall.get("RecallDate") or "")[:10],
            "title": str(recall.get("Title") or ""),
            "url": str(recall.get("URL") or "")}


def check_recall(brand: str | None, model: str | None, title: str | None,
                 fetch: Fetch) -> RecallCheck:
    """Check one item against CPSC recalls for its brand.

    Args:
        brand: Brand read from the photos or typed by the admin.
        model: Specific model name, if known ("FastAction Fold").
        title: Full item title ("Graco FastAction Fold stroller").
        fetch: brand -> recalls, or None when CPSC can't be reached.
    """
    if not brand or not brand.strip():
        return RecallCheck("unknown", "no brand, so recalls can't be checked")
    # "Dr. Brown's" -> "Dr. Brown": CPSC's title search is a plain substring match.
    recalls = fetch(re.sub(r"['\u2019]s$", "", brand.strip()))
    if recalls is None:
        return RecallCheck("unknown", "CPSC recall database unreachable")
    brand_words = _words(brand)
    model_words = _words(model) - brand_words
    item_words = _words(title) - brand_words
    recalled, possible = [], []
    # A model number read off the label is exact: either a recall names it or it's clear.
    exact = bool(model) and any(ch.isdigit() for ch in model or "")
    for recall in recalls:
        words = _recall_words(recall)
        if model_words and model_words <= words:
            recalled.append(_summary(recall))
        elif not exact and ((item_words and item_words <= words)
                            or _partial_model(model_words, words)):
            possible.append(_summary(recall))
    if recalled:
        first = recalled[0]
        return RecallCheck("recalled", f"CPSC recall {first['number']} ({first['date']}): "
                           f"{first['title']}", recalled)
    if possible:
        first = possible[0]
        return RecallCheck("possible", f"may match CPSC recall {first['number']} "
                           f"({first['date']}): {first['title']}", possible)
    if recalls:
        return RecallCheck("clear", f"{len(recalls)} CPSC recall(s) for {brand.strip()}, "
                           "none name this item")
    return RecallCheck("clear", f"no CPSC recalls for {brand.strip()}")


def _partial_model(model_words: set[str], recall_words: set[str]) -> bool:
    """A recall naming part of a multi-word model ("FastAction Fold" for a "FastAction
    Fold Click Connect") is a "possible" match: model families share recalls, so it
    goes to REVIEW rather than "clear". Two shared words at least, so a lone generic
    word ("fold", "lite") never counts.
    """
    return len(model_words) >= 2 and len(model_words & recall_words) >= 2


def cpsc_fetch(client: httpx.Client | None = None) -> Fetch:
    """A fetch function that searches CPSC recall titles and manufacturers by brand."""
    http = client or httpx.Client(timeout=TIMEOUT)

    def fetch(brand: str) -> list[dict[str, Any]] | None:
        merged: dict[str, dict[str, Any]] = {}
        for param in ("RecallTitle", "Manufacturer"):
            try:
                resp = http.get(CPSC_URL, params={"format": "json", param: brand})
                resp.raise_for_status()
                rows = resp.json()
            except (httpx.HTTPError, ValueError) as exc:
                log.warning("cpsc_fetch_failed", brand=brand, param=param, error=str(exc))
                return None
            if not isinstance(rows, list):
                return None
            for row in rows:
                if isinstance(row, dict):
                    merged[str(row.get("RecallNumber") or row.get("RecallID"))] = row
        return list(merged.values())

    return fetch


def make_recall(fetch: Fetch | None = None) -> Callable[[str | None, str | None, str | None],
                                                         RecallCheck]:
    """The recall checker the pipeline calls: (brand, model, title) -> RecallCheck."""
    real = fetch or cpsc_fetch()

    def check(brand: str | None, model: str | None, title: str | None) -> RecallCheck:
        return check_recall(brand, model, title, real)

    return check
