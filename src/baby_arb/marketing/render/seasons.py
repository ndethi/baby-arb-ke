"""Seasonal looks for the studio template: colours, a badge, decorations, a hashtag.

A season is switched on per listing, either by a tag in the drop's caption line
(`#xmas`, `#easter`, ...) or by an edit ("christmas look", "no season"). It is
stored in `Layout.season` and only changes the graphic and the caption; the
admin's price is never touched.

Rules every theme keeps (tests/test_marketing_seasons.py):
- the badge never states a price, a percentage or a discount: an "offer" here
  is the admin's price shown in seasonal colours, nothing more;
- decorations sit on the edges (never over the middle of the photo) and carry
  no text, so the creative checks and TikTok's no-promotional-overlay rule are
  unaffected (the badge is hidden in the clean TikTok video);
- the price tag keeps dark ink on a light colour for contrast.

`suggest(day)` names the seasons whose window includes a date, so the preview
can mention them. Windows are approximate on purpose: they only prompt the
admin, who decides. Eid moves with the moon, so it has no window: tag it.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal

Season = Literal[
    "xmas", "new_year", "easter", "mothers_day", "fathers_day", "back_to_school",
    "black_friday", "eid", "kenya", "offer",
]
Shape = Literal["snowflake", "star", "sparkle", "heart", "egg", "confetti", "crescent",
                "pencil", "dot", "bauble"]


@dataclass(frozen=True)
class Theme:
    """One seasonal look."""

    name: Season
    label: str  # how the bot names it in echoes and hints
    badge: str  # the ribbon on the graphic: no prices, no percentages
    emoji: str  # first character of the badge and the caption line
    hashtag: str
    caption_line: str
    tag: str  # price tag colour (dark ink stays readable on it)
    cta: str  # call-to-action pill colour (white text)
    accent: str  # badge and brand highlight
    shapes: tuple[Shape, ...]
    colors: tuple[str, ...]  # decoration colours
    aliases: tuple[str, ...] = ()


THEMES: dict[str, Theme] = {t.name: t for t in (
    Theme("xmas", "Christmas", "Christmas gift pick", "🎄", "#christmasgifts",
          "A Christmas gift that's ready to use.", "#ffe27a", "#c8202f", "#e23b3b",
          ("snowflake", "bauble", "star"), ("#ffffff", "#e23b3b", "#2f9e5b", "#ffd84d"),
          ("christmas", "xmas", "x-mas", "festive", "holiday", "holidays")),
    Theme("new_year", "New Year", "New year, new gear", "✨", "#newyear",
          "Start the new year sorted.", "#ffd84d", "#1f2a5a", "#ffd84d",
          ("sparkle", "confetti", "star"), ("#ffd84d", "#ffffff", "#f6c1d4", "#8fd3ff"),
          ("new year", "newyear", "ny")),
    Theme("easter", "Easter", "Easter pick", "🐣", "#easterkenya",
          "Ready for Easter weekend.", "#fff1a8", "#7c5cc4", "#b9a3f0",
          ("egg", "dot"), ("#f6c1d4", "#b9e4c9", "#fff1a8", "#b9d7f6", "#d7c4f5"),
          ("easter",)),
    Theme("mothers_day", "Mother's Day", "For Mum", "💐", "#mothersday",
          "A little help for Mum this Mother's Day.", "#ffd6e2", "#d24a7c", "#ff8fb3",
          ("heart", "dot"), ("#ff8fb3", "#ffffff", "#ffd6e2"),
          ("mothers day", "mother's day", "mothersday", "mum", "mom")),
    Theme("fathers_day", "Father's Day", "For Dad", "👔", "#fathersday",
          "Make Dad's day easier this Father's Day.", "#cfe8ff", "#2363a8", "#7cc0ff",
          ("star", "dot"), ("#7cc0ff", "#ffffff", "#ffd84d"),
          ("fathers day", "father's day", "fathersday", "dad")),
    Theme("back_to_school", "Back to school", "Back to school", "🎒", "#backtoschool",
          "Back-to-school season: one less thing to buy new.", "#ffe27a", "#2f8f5b", "#ffd84d",
          ("pencil", "dot"), ("#ffd84d", "#f0643c", "#7cc0ff", "#2f9e5b"),
          ("back to school", "backtoschool", "school", "bts", "opening")),
    Theme("black_friday", "Black Friday", "Black Friday find", "🖤", "#blackfriday",
          "Black Friday week find.", "#ffd84d", "#111111", "#ffd84d",
          ("sparkle", "star"), ("#ffd84d", "#ffffff"),
          ("black friday", "blackfriday", "bf", "cyber monday")),
    Theme("eid", "Eid", "Eid Mubarak", "🌙", "#eidmubarak",
          "Eid Mubarak from babyReShop KE.", "#f5e3a3", "#11785a", "#e8c766",
          ("crescent", "star", "dot"), ("#e8c766", "#ffffff"),
          ("eid", "eid mubarak", "eid al fitr", "eid al adha", "idd")),
    Theme("kenya", "Kenyan holiday", "Happy holiday, Kenya", "🇰🇪", "#kenya",
          "Happy holiday from babyReShop KE.", "#ffffff", "#bb1e2d", "#2f9e5b",
          ("confetti", "dot"), ("#000000", "#bb1e2d", "#2f9e5b", "#ffffff"),
          ("kenya", "kenyan holiday", "madaraka", "mashujaa", "jamhuri", "national holiday")),
    Theme("offer", "Offer", "This week's offer", "🏷️", "#babydeals",
          "On offer this week.", "#ffd84d", "#d4471c", "#ffd84d",
          ("confetti", "sparkle"), ("#ffd84d", "#f0643c", "#ffffff", "#8fd3ff"),
          ("offer", "sale", "deal", "promo", "special")),
)}
SEASONS: tuple[str, ...] = tuple(THEMES)

# Panel template: the colour of the bottom panel per look (white text, light price on it).
PANEL_DEFAULT = "#1b2130"
PANELS: dict[str, str] = {
    "xmas": "#123526", "new_year": "#1f2a5a", "easter": "#4a3880", "mothers_day": "#7a2a4c",
    "fathers_day": "#1d3f66", "back_to_school": "#1f5a3d", "black_friday": "#111111",
    "eid": "#0d4d3a", "kenya": "#1b1b1b", "offer": "#3a1d12",
}


def luminance(color: str) -> float:
    """Relative luminance of a #rrggbb colour (0 black .. 1 white)."""
    r, g, b = (int(color[i:i + 2], 16) / 255 for i in (1, 3, 5))

    def lin(c: float) -> float:
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


def panel_colors(theme: Theme | None) -> dict[str, str]:
    """Panel, price and call-to-action colours for the panel template.

    The call to action uses the theme's CTA colour unless it would vanish into
    the panel (Black Friday's black on black); then the accent with readable ink.
    """
    if theme is None:
        return {"panel": PANEL_DEFAULT, "price": "#ffd84d", "cta": "#f0643c", "cta_ink": "#ffffff"}
    panel = PANELS.get(theme.name, PANEL_DEFAULT)
    cta = theme.cta
    if abs(luminance(cta) - luminance(panel)) < 0.1:
        cta = theme.accent
    return {"panel": panel, "price": theme.tag, "cta": cta, "cta_ink": ink_on(cta)}


def ink_on(color: str) -> str:
    """Dark or white text, whichever reads better on a #rrggbb colour."""
    r, g, b = (int(color[i:i + 2], 16) / 255 for i in (1, 3, 5))

    def lin(c: float) -> float:
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    lum = 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)
    return "#1b2130" if lum > 0.22 else "#ffffff"


def find(word: str) -> str | None:
    """Season name for a word or phrase ("christmas", "#xmas", "mothers day")."""
    w = " ".join(word.lower().lstrip("#").replace("_", " ").replace("-", " ").split())
    for theme in THEMES.values():
        if w == theme.name.replace("_", " ") or w in {a.replace("-", " ") for a in theme.aliases}:
            return theme.name
    return None


# --------------------------------------------------------------------------- decorations

@dataclass(frozen=True)
class Deco:
    """One decoration, in canvas pixels."""

    shape: Shape
    x: float
    y: float
    size: float
    rotate: float
    color: str
    opacity: float


Box = tuple[float, float, float, float]  # x0, y0, x1, y1


def _hits(x: float, y: float, r: float, boxes: tuple[Box, ...]) -> bool:
    return any(x0 - r < x < x1 + r and y0 - r < y < y1 + r for x0, y0, x1, y1 in boxes)


def decorations(season: str, width: int, height: int, band: int, full_bleed: bool,
                avoid: tuple[Box, ...] = ()) -> list[Deco]:
    """Decorations along the edges: the top band, and (around a card) the sides.

    Deterministic per season and canvas size, so a re-render looks the same.
    `band` is the height of the top area kept for them; on a full-bleed photo
    only the top band and the very corners are used. Nothing lands on an
    `avoid` box (the wordmark and the code); a shape that can't be placed is
    left out.
    """
    theme = THEMES[season]
    rng = random.Random(f"{season}:{width}x{height}")
    out: list[Deco] = []
    count = 14 if full_bleed else 22
    for i in range(count):
        top = i < count * 0.6 or full_bleed
        size = round(rng.uniform(34, 74), 1)
        for _ in range(12):
            if top:
                x, y = rng.uniform(0, width), rng.uniform(-20, band)
            else:
                side = rng.choice((rng.uniform(-10, 40), rng.uniform(width - 40, width + 10)))
                x, y = side, rng.uniform(band, height * 0.62)
            if not _hits(x, y, size / 2, avoid):
                break
        else:
            continue
        shape = theme.shapes[i % len(theme.shapes)]
        out.append(Deco(shape, round(x, 1), round(y, 1), size,
                        round(rng.uniform(-35, 35), 1), theme.colors[i % len(theme.colors)],
                        round(rng.uniform(0.55, 0.95), 2)))
    return out


# --------------------------------------------------------------------------- suggestions

def easter_sunday(year: int) -> date:
    """Western Easter Sunday (anonymous Gregorian algorithm)."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    m = (32 + 2 * e + 2 * i - h - k) % 7
    n = (a + 11 * h + 22 * m) // 451
    month = (h + m - 7 * n + 114) // 31
    day = (h + m - 7 * n + 114) % 31 + 1
    return date(year, month, day)


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    first = date(year, month, 1)
    return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))


def windows(year: int) -> dict[str, list[tuple[date, date]]]:
    """Approximate date windows per season for one year (inclusive)."""
    easter = easter_sunday(year)
    mothers = _nth_weekday(year, 5, 6, 2)  # 2nd Sunday of May
    fathers = _nth_weekday(year, 6, 6, 3)  # 3rd Sunday of June
    black_friday = _nth_weekday(year, 11, 3, 4) + timedelta(days=1)

    def around(day: date, before: int, after: int = 0) -> tuple[date, date]:
        return day - timedelta(days=before), day + timedelta(days=after)

    return {
        "xmas": [(date(year, 12, 1), date(year, 12, 26))],
        "new_year": [(date(year, 12, 27), date(year, 12, 31)), (date(year, 1, 1), date(year, 1, 7))],
        "easter": [around(easter, 14, 1)],
        "mothers_day": [around(mothers, 14)],
        "fathers_day": [around(fathers, 14)],
        # Kenyan school terms open early Jan, late Apr and late Aug.
        "back_to_school": [(date(year, 1, 1), date(year, 1, 10)),
                           (date(year, 4, 18), date(year, 5, 3)),
                           (date(year, 8, 18), date(year, 9, 2))],
        "black_friday": [(black_friday - timedelta(days=7), black_friday + timedelta(days=3))],
        # Madaraka (1 Jun), Mashujaa (20 Oct), Jamhuri (12 Dec).
        "kenya": [around(date(year, 6, 1), 3), around(date(year, 10, 20), 3),
                  around(date(year, 12, 12), 3)],
    }


def suggest(day: date) -> list[str]:
    """Seasons whose window includes `day`, in THEMES order."""
    wins = windows(day.year)
    return [name for name in SEASONS
            if any(start <= day <= end for start, end in wins.get(name, []))]
