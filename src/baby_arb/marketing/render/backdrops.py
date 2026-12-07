"""AI backdrops: empty scenes the panel and studio templates put behind the photo card.

Made with an image model (Cloudflare Workers AI FLUX.1 schnell by default, or
Gemini), kept inside the engine's rules:

- **Never the item.** Prompts describe an empty room only (positive wording: FLUX
  draws whatever a prompt names, even after "no"). The real photo is placed on top
  as a framed card by the template and is never sent to, or changed by, the model.
  Scenes that still show toys, baby furniture or people are deleted by the admin.
- **A library, not a call per listing.** Scenes are made ahead of time with
  `baby-arb mkt backdrops make` into `BACKDROPS_DIR/<look>/<aspect>/NN.png`
  (gitignored) and reused. Each listing gets a random scene at intake and keeps it
  through its edit rounds; "new background" picks another. Rendering stays free.
- **Admin first.** Nothing is posted without the usual preview and approval; a
  scene the admin dislikes is deleted from the folder (`mkt backdrops list`).
- Every generation goes through `marketing/llm.generate_image`, under the daily cap.

`<look>` is a season name from `seasons.THEMES`, or `everyday` when no season is on.
"""

from __future__ import annotations

import secrets
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from baby_arb.config import Settings
from baby_arb.marketing.llm import ImageResult
from baby_arb.marketing.render import seasons

EVERYDAY = "everyday"
LOOKS: tuple[str, ...] = (EVERYDAY, *seasons.SEASONS)
# Asset format -> aspect ratio of its backdrop (story and TikTok share 9:16).
ASPECTS: dict[str, str] = {"feed": "4:5", "story": "9:16", "tiktok": "9:16", "end": "9:16"}
MAX_PER_CALL = 6
SUFFIXES = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp"}

# FLUX has no negative prompt: naming a thing, even as "no toys", draws it. So the
# prompts only describe an empty room and never mention babies, toys or products.
BASE_PROMPT = (
    "Architectural interior photograph of an empty, minimalist room: {scene} Large areas of "
    "plain wall and floor, calm and softly out of focus in the middle. {light}, shallow depth "
    "of field, clean Scandinavian style, uncluttered. {aspect} composition."
)
WARM = "Warm natural light"

SCENES: dict[str, str] = {
    EVERYDAY: "a sunlit corner with a pale plaster wall, a light oak floor, a tall potted plant "
              "and a linen curtain at the edges.",
    "xmas": "a living room at Christmas, warm fairy lights along the window, a decorated tree "
            "with red and gold baubles softly blurred at one edge, a pine garland.",
    "new_year": "a festive evening room, strings of soft gold lights and a few streamers at the "
                "edges, deep navy and gold tones.",
    "easter": "a spring morning room with a pastel wall, a vase of fresh tulips at one edge and "
              "soft green leaves.",
    "mothers_day": "a gentle room in soft pink tones, a vase of peonies at one edge, morning "
                   "light through a sheer curtain.",
    "fathers_day": "a calm room in soft blue tones, a wooden shelf with a plant at one edge, "
                   "morning light.",
    "back_to_school": "a bright study corner with a light wooden desk edge, a pinboard and a "
                      "plant at the far edges, crisp daylight.",
    "black_friday": "a dark studio room with a charcoal wall, soft gold rim lighting and "
                    "subtle bokeh at the edges.",
    "eid": "an elegant evening room, warm lantern light at the edges, deep green and gold tones.",
    "kenya": "a sunny room with warm daylight, a woven rug edge and green leaves at the edges.",
    "offer": "a cheerful room with a warm yellow wall, coral tones and paper streamers at the "
             "edges.",
}

ImageMaker = Callable[[str, str], ImageResult]  # (prompt, aspect ratio) -> result


def backdrop_dir(settings: Settings) -> Path | None:
    """The library renders should use: None while BACKDROPS_ENABLED is off."""
    return Path(settings.backdrops_dir) if settings.backdrops_enabled else None


def aspect_dir(aspect: str) -> str:
    """Folder name for an aspect ratio: "9:16" -> "9x16"."""
    return aspect.replace(":", "x")


def look_for(season: str | None) -> str:
    """The library look for a listing's season (None -> everyday)."""
    return season if season in seasons.THEMES else EVERYDAY


def prompt_for(look: str, aspect: str) -> str:
    """The generation prompt for one look and aspect ratio."""
    light = "Soft evening light" if look in {"new_year", "black_friday", "eid"} else WARM
    return BASE_PROMPT.format(aspect="Portrait " + aspect, scene=SCENES[look], light=light)


def library(root: Path, look: str, aspect: str) -> list[Path]:
    """Scenes in the library for a look and aspect ratio, sorted by name."""
    folder = root / look / aspect_dir(aspect)
    if not folder.is_dir():
        return []
    return sorted(p for p in folder.iterdir() if p.suffix.lower() in set(SUFFIXES.values()))


def new_seed() -> int:
    """A random scene seed for a listing (not for security; secrets avoids bandit B311)."""
    return secrets.randbelow(2**31)


def pick(root: Path, season: str | None, fmt: str, code: str,
         seed: int | None = None) -> Path | None:
    """The scene for one asset, None if the library is empty.

    `seed` is the listing's random scene seed (Layout.scene_seed); listings from
    before it existed fall back to their code, so their look doesn't change.
    """
    scenes = library(root, look_for(season), ASPECTS[fmt])
    if not scenes:
        return None
    index = seed if seed is not None else zlib.crc32(code.encode())
    return scenes[index % len(scenes)]


def _looks_like_image(data: bytes) -> bool:
    return data.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")) or (
        data[:4] == b"RIFF" and data[8:12] == b"WEBP")


@dataclass
class MakeResult:
    """Files written and failures from one `make` run."""

    written: list[Path] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def make(root: Path, look: str, aspect: str, count: int, maker: ImageMaker) -> MakeResult:
    """Generate `count` new scenes for a look and aspect into the library.

    Stops at the first degraded call (cap reached, no key, provider error): the
    reason is returned, and no further calls are made.

    Raises:
        ValueError: unknown look or aspect, or a count outside 1..MAX_PER_CALL.
    """
    if look not in SCENES:
        raise ValueError(f"unknown look {look}; have {', '.join(LOOKS)}")
    if aspect not in set(ASPECTS.values()):
        raise ValueError(f"unknown aspect {aspect}; have 4:5 or 9:16")
    if not 1 <= count <= MAX_PER_CALL:
        raise ValueError(f"count must be 1..{MAX_PER_CALL}")
    folder = root / look / aspect_dir(aspect)
    folder.mkdir(parents=True, exist_ok=True)
    taken = {p.stem for p in folder.iterdir()}
    out = MakeResult()
    n = 0
    for _ in range(count):
        result = maker(prompt_for(look, aspect), aspect)
        if result.degraded or not result.data:
            out.errors.append(result.reason or "no image")
            break
        if not _looks_like_image(result.data):
            out.errors.append("the model returned something that is not an image")
            continue
        while f"{n + 1:02d}" in taken:
            n += 1
        n += 1
        path = folder / f"{n:02d}{SUFFIXES.get(result.mime or '', '.png')}"
        path.write_bytes(result.data)
        taken.add(path.stem)
        out.written.append(path)
    return out
