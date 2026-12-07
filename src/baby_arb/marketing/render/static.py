"""Render listing graphics: Jinja2 HTML templates -> PNG with Playwright.

Assets per round (ENGINE_SPEC Phase 1, Render):
- feed_4x5.png   1080x1350: hero photo, price, code, condition, CTA strip,
  "Seller listing" tag on L-codes.
- story_9x16.png 1080x1920: same elements inside story-safe margins.
- tiktok/NN.png  1080x1920: one frame per photo; price and code on the first,
  the details strip on the second.

The details strip shows up to MAX_CHIPS short looked-up facts ("6m+", "45x42x34
cm") above the price; facts come with a source and the admin sees them on the
preview before anything is posted.

Real photos only: the template frames the photo and never alters it. With
AI backdrops on (render/backdrops.py), an empty pre-made scene replaces the
blurred copy behind the photo card, and the feed uses the card too. The
"new in Nairobi from KES X" anchor appears only when the admin gave a
reference price. Deterministic: no model calls.

The browser is Playwright's bundled Chromium when installed, else the
system Google Chrome (`channel="chrome"`), which GitHub's Ubuntu runners
and this Mac both have.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape
from playwright.sync_api import Browser, Page, sync_playwright
from playwright.sync_api import Error as PlaywrightError

from baby_arb.marketing.render import backdrops, seasons
from baby_arb.marketing.render.checks import MEASURE_JS, MIN_TEXT_PX, Expectation, check_asset
from baby_arb.marketing.render.layout import (
    MAX_STEP,
    MIN_STEP,
    SCENE_TEMPLATES,
    TEMPLATE_VERSION,
    Focus,
    Layout,
)

REPO_ROOT = Path(__file__).resolve().parents[4]
TEMPLATES_DIR = REPO_ROOT / "assets" / "templates"

BASE_PX: dict[str, int] = {
    "price": 96, "code": 44, "condition": 44, "cta": 52, "anchor": 38, "seller_tag": 40,
    "details": 34, "title": 50, "season": 34,
}
MAX_CHIPS = 3
# Template name -> file in assets/templates. classic and bold share one file.
TEMPLATE_FILES: dict[str, str] = {"studio": "studio.html.j2", "panel": "panel.html.j2"}
MAX_CHIP_CHARS = 26
STEP = 0.15

FOCUS_CSS: dict[str, str] = {
    "center": "50% 50%", "top": "50% 15%", "bottom": "50% 85%",
    "left": "15% 50%", "right": "85% 50%",
}


@dataclass(frozen=True)
class Format:
    """Canvas and safe-area geometry for one asset type."""

    name: str
    width: int
    height: int
    margin_x: int
    safe_top: int
    safe_bottom: int
    cta_height: int = 0
    cta_bottom: int = 0


FEED = Format("feed", 1080, 1350, 48, 48, 190, cta_height=140)
STORY = Format("story", 1080, 1920, 64, 270, 520, cta_height=140, cta_bottom=300)
TIKTOK = Format("tiktok", 1080, 1920, 64, 180, 480)


@dataclass(frozen=True)
class ListingView:
    """The listing fields a render needs (no database objects)."""

    code: str
    price: int | None
    grade: str | None = None
    age_range: str | None = None
    ref_new_price: int | None = None
    seller: bool = False
    content: bool = False  # C-code: no price, no buy CTA
    chips: tuple[str, ...] = ()  # short looked-up facts for the details strip
    title: str | None = None  # item title; shown by the studio template


@dataclass
class RenderResult:
    """Paths and remaining issues per asset name."""

    paths: dict[str, Path] = field(default_factory=dict)
    issues: dict[str, list[str]] = field(default_factory=dict)

    @property
    def all_issues(self) -> list[str]:
        """Issues across assets, prefixed by asset name."""
        return [f"{name}: {msg}" for name, msgs in self.issues.items() for msg in msgs]


class RenderError(RuntimeError):
    """Rendering could not run (no browser, missing photo)."""


def kes(amount: int) -> str:
    """Format whole shillings: 2000 -> "KES 2,000"."""
    return f"KES {amount:,}"


def px_for(element: str, step: int) -> int:
    """Pixel size for an element at a size step, never under MIN_TEXT_PX."""
    step = max(MIN_STEP, min(MAX_STEP, step))
    return max(MIN_TEXT_PX, round(BASE_PX[element] * (1 + STEP * step)))


def _condition_text(view: ListingView) -> str | None:
    parts = []
    if view.grade:
        parts.append(f"Grade {view.grade}")
    if view.age_range:
        parts.append(view.age_range)
    return " · ".join(parts) or None


def _anchor_style(layout: Layout, price_px: int) -> str:
    pos = layout.position("price")
    vertical, horizontal = pos.split("-")
    offset = round(price_px * 1.61) + 16  # badge: 1.05 line + 2 x 0.28em padding
    return f"{horizontal}: 0; {vertical}: {offset}px;"


def _details_style(layout: Layout, px: dict[str, int], above_price: bool,
                   anchor_shown: bool) -> str:
    """Stack the strip above the price (and the anchor line when shown)."""
    vertical, horizontal = layout.position("price").split("-")
    offset = 0
    if above_price:
        offset = round(px["price"] * 1.61) + 16
        if anchor_shown:
            offset += round(px["anchor"] * 1.75) + 14
    justify = "flex-end" if horizontal == "right" else "flex-start"
    return f"{horizontal}: 0; {vertical}: {offset}px; justify-content: {justify};"


def _env() -> Environment:
    return Environment(
        loader=FileSystemLoader(str(TEMPLATES_DIR)),
        autoescape=select_autoescape(["html", "j2"]),
    )


def build_context(
    view: ListingView, layout: Layout, fmt: Format, photo: Path, focus: Focus, first: bool,
    details_frame: bool = False, backdrop: Path | None = None,
) -> dict[str, Any]:
    """Template variables for one asset.

    `details_frame` marks the TikTok frame that carries the details strip;
    `backdrop` is an AI scene to put behind the photo card (studio template).
    """
    if layout.template not in SCENE_TEMPLATES:
        backdrop = None
    px = {el: px_for(el, layout.step(el)) for el in BASE_PX}
    show_price = view.price is not None and not view.content and (fmt.name != "tiktok" or first)
    needs_cta = fmt.name in {"feed", "story"} and not view.content
    seller_tag_top = 0
    if layout.shown("condition") and layout.position("condition") == "top-left":
        seller_tag_top = round(px["condition"] * 1.61) + 14
    anchor_text = (
        f"New in Nairobi from {kes(view.ref_new_price)}"
        if view.ref_new_price and not view.seller and show_price
        else None
    )
    chips = [c for c in view.chips if len(c) <= MAX_CHIP_CHARS][:MAX_CHIPS]
    show_details = bool(chips) and layout.shown("details") and (
        fmt.name in {"feed", "story"} or details_frame
    )
    return {
        "template": layout.template,
        "template_version": TEMPLATE_VERSION,
        "width": fmt.width,
        "height": fmt.height,
        "photo_height": fmt.height,
        "margin_x": fmt.margin_x,
        "safe_top": fmt.safe_top,
        "safe_bottom": fmt.safe_bottom,
        "cta_height": fmt.cta_height,
        "cta_bottom": fmt.cta_bottom,
        "hero_src": photo.resolve().as_uri(),
        "focus": FOCUS_CSS[focus],
        "px": px,
        "pos": {el: layout.position(el) for el in ("price", "code", "condition")},
        "show": {el: layout.shown(el) for el in ("condition", "cta", "anchor")},
        "code": view.code,
        "price_text": kes(view.price) if show_price and view.price is not None else None,
        "condition_text": _condition_text(view) if (fmt.name != "tiktok" or first) else None,
        "anchor_text": anchor_text,
        "anchor_style": _anchor_style(layout, px["price"]),
        "details": chips if show_details else [],
        "details_style": _details_style(layout, px, show_price,
                                        bool(anchor_text) and layout.shown("anchor")),
        "seller": view.seller,
        "seller_tag_top": seller_tag_top,
        "cta_text": f"DM {view.code} to buy" if needs_cta else None,
        # Studio template only (the classic template ignores these).
        "fmt": fmt.name,
        "title_text": view.title if view.title and (fmt.name != "tiktok" or first) else None,
        "align": "right" if layout.position("price").endswith("right") else "left",
        "scrim_bottom": round(fmt.height * (0.55 if fmt.name == "feed" else 0.5)),
        "cta_gap": 18,
        "layer": "all",
        "backdrop_src": backdrop.resolve().as_uri() if backdrop else None,
        **_season_context(layout, fmt, backdrop is not None),
    }


# Height of the top band kept for seasonal decorations, per format.
DECO_BAND: dict[str, int] = {"feed": 150, "story": 250, "tiktok": 170}


def _header_boxes(fmt: Format) -> tuple[seasons.Box, ...]:
    """Wordmark, code chip and seasonal ribbon of the studio header, with room to spare."""
    top, bottom = fmt.safe_top - 16, fmt.safe_top + 76
    ribbon = (fmt.margin_x - 16, bottom, fmt.margin_x + 600, bottom + 90)
    return ((fmt.margin_x - 16, top, fmt.margin_x + 360, bottom),
            (fmt.width - fmt.margin_x - 280, top, fmt.width - fmt.margin_x + 16, bottom), ribbon)


def _season_context(layout: Layout, fmt: Format, scene: bool = False) -> dict[str, Any]:
    """Seasonal look (studio template only): theme colours, ribbon, decorations.

    On an AI scene the scene carries the season, so the drawn shapes are left out.
    """
    theme = seasons.THEMES.get(layout.season or "")
    if theme is None or layout.template not in SCENE_TEMPLATES:
        return {"season": None, "season_badge": False, "ribbon_ink": None, "deco": [],
                "colors": seasons.panel_colors(None)}
    return {
        "colors": seasons.panel_colors(theme),
        "season": theme,
        "season_badge": True,
        "ribbon_ink": seasons.ink_on(theme.accent),
        "deco": [] if scene else seasons.decorations(
            theme.name, fmt.width, fmt.height, DECO_BAND[fmt.name], fmt.name == "feed",
            avoid=_header_boxes(fmt)),
    }


@contextmanager
def open_browser(channel: str | None = None) -> Iterator[Browser]:
    """Launch headless Chromium, falling back to the system Chrome.

    Raises:
        RenderError: no usable browser.
    """
    with sync_playwright() as p:
        errors: list[str] = []
        attempts: list[dict[str, Any]] = (
            [{"channel": channel}] if channel else [{}, {"channel": "chrome"}]
        )
        for kwargs in attempts:
            try:
                browser = p.chromium.launch(**kwargs)
            except PlaywrightError as exc:
                errors.append(str(exc).splitlines()[0])
                continue
            try:
                yield browser
            finally:
                browser.close()
            return
        raise RenderError("no browser for rendering: " + " | ".join(errors))


def _render_one(
    page: Page, html: str, html_path: Path, out: Path, exp: Expectation
) -> list[str]:
    html_path.write_text(html, encoding="utf-8")
    page.set_viewport_size({"width": exp.width, "height": exp.height})
    page.goto(html_path.resolve().as_uri())
    page.wait_for_load_state("load")
    measures: list[dict[str, Any]] = page.evaluate(MEASURE_JS)
    out.parent.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(out), full_page=False)
    return check_asset(measures, exp)


LAYERS = ("base", "chrome", "text")


def layer_paths(frame: Path) -> tuple[Path, Path, Path]:
    """Where the video layers of a TikTok frame live: (photo, fixed chrome, text)."""
    base, chrome, text = (frame.with_name(f"{frame.stem}_{layer}.png") for layer in LAYERS)
    return base, chrome, text


def clean_chrome_path(frame: Path) -> Path:
    """The TikTok upload's chrome layer: the code without the logo (TikTok API rules)."""
    return frame.with_name(f"{frame.stem}_chrome_clean.png")


def end_card_path(frame_dir: Path) -> Path:
    """The video's end card, next to the TikTok frames."""
    return frame_dir / "end.png"


def _shoot(page: Page, html: str, html_path: Path, out: Path, size: tuple[int, int],
           transparent: bool = False) -> None:
    """Screenshot a page without creative checks (video layers and end card)."""
    html_path.write_text(html, encoding="utf-8")
    page.set_viewport_size({"width": size[0], "height": size[1]})
    page.goto(html_path.resolve().as_uri())
    page.wait_for_load_state("load")
    out.parent.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(out), full_page=False, omit_background=transparent)


def render_listing(
    view: ListingView,
    photos: dict[int, Path],
    layout: Layout,
    out_dir: Path,
    *,
    browser: Browser | None = None,
    channel: str | None = None,
    backdrop_dir: Path | None = None,
) -> RenderResult:
    """Render feed, story and TikTok frames for one round into `out_dir`.

    Args:
        view: Listing fields.
        photos: Photo number -> local file.
        layout: Render state (order, sizes, positions, toggles, crops).
        out_dir: Round directory, e.g. assets/ready/P-0007/r1.
        browser: Reuse an open browser (tests); otherwise one is launched.
        channel: Force a browser channel.
        backdrop_dir: AI backdrop library (BACKDROPS_DIR); None renders without.

    Raises:
        RenderError: a photo is missing or no browser is available.
    """
    order = [n for n in layout.photo_order if n in photos] or sorted(photos)
    if not order:
        raise RenderError(f"{view.code}: no photos to render")
    for n in order:
        if not photos[n].is_file():
            raise RenderError(f"{view.code}: photo {n} missing at {photos[n]}")

    if browser is None:
        with open_browser(channel) as owned:
            return render_listing(view, photos, layout, out_dir, browser=owned,
                                  backdrop_dir=backdrop_dir)

    env = _env()
    template = env.get_template(TEMPLATE_FILES.get(layout.template, "listing.html.j2"))
    result = RenderResult()
    work = out_dir / "_html"
    work.mkdir(parents=True, exist_ok=True)
    use_scene = (backdrop_dir is not None and layout.template in SCENE_TEMPLATES
                 and layout.shown("backdrop"))

    def scene(fmt_name: str) -> Path | None:
        if not use_scene or backdrop_dir is None:
            return None
        return backdrops.pick(backdrop_dir, layout.season, fmt_name, view.code,
                              layout.scene_seed)

    page = browser.new_page(device_scale_factor=1)
    try:
        jobs: list[tuple[str, Format, int, bool, Path]] = [
            ("feed", FEED, order[0], True, out_dir / "feed_4x5.png"),
            ("story", STORY, order[0], True, out_dir / "story_9x16.png"),
        ]
        for i, n in enumerate(order, start=1):
            jobs.append((f"tiktok_{i}", TIKTOK, n, i == 1, out_dir / "tiktok" / f"{i:02d}.png"))
        for name, fmt, n, first, out in jobs:
            ctx = build_context(view, layout, fmt, photos[n], layout.crops.get(n, "center"),
                                first, details_frame=name == "tiktok_2",
                                backdrop=scene(fmt.name))
            exp = Expectation(
                width=fmt.width,
                height=fmt.height,
                code=view.code,
                price_text=ctx["price_text"],
                needs_cta=fmt.name in {"feed", "story"} and not view.content,
                seller=view.seller,
                safe_top=fmt.safe_top,
                safe_bottom=fmt.safe_bottom,
                flaw_zones=tuple(layout.flaw_zones) if n == order[0] else (),
            )
            html = template.render(**ctx)
            result.issues[name] = _render_one(page, html, work / f"{name}.html", out, exp)
            result.paths[name] = out
            if fmt.name == "tiktok" and layout.template in SCENE_TEMPLATES:
                # Layers for the video: the photo zooms, the text slides in on top.
                size = (fmt.width, fmt.height)
                for layer, path in zip(LAYERS, layer_paths(out), strict=True):
                    _shoot(page, template.render(**{**ctx, "layer": layer}),
                           work / f"{name}_{layer}.html", path, size, layer != "base")
                _shoot(page, template.render(**{**ctx, "layer": "chrome clean"}),
                       work / f"{name}_chrome_clean.html", clean_chrome_path(out), size, True)
        if layout.template in SCENE_TEMPLATES:
            ctx = build_context(view, layout, TIKTOK, photos[order[0]],
                                layout.crops.get(order[0], "center"), True,
                                backdrop=scene("end"))
            _shoot(page, template.render(**{**ctx, "fmt": "end"}), work / "end.html",
                   end_card_path(out_dir / "tiktok"), (TIKTOK.width, TIKTOK.height))
    finally:
        page.close()
    return result
