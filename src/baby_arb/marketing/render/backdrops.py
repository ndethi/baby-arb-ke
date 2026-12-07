"""AI backdrops: empty scenes the panel and studio templates put behind the photo card.

Made with an image model (Cloudflare Workers AI FLUX.1 schnell by default, or
Gemini), kept inside the engine's rules:

- **Never the item.** Prompts ask for an empty surface or room with no products,
  baby gear, people, text or logos. The real photo is placed on top as a framed
  card by the template and is never sent to, or changed by, the model.
- **A library, not a call per listing.** Scenes are made ahead of time with
  `baby-arb mkt backdrops make` into `BACKDROPS_DIR/<look>/<aspect>/NN.png`
  (gitignored) and reused. Rendering stays deterministic and free: a listing
  picks a scene from its code, so a re-render looks the same.
- **Admin first.** Nothing is posted without the usual preview and approval; a
  scene the admin dislikes is deleted from the folder (`mkt backdrops list`).
- Every generation goes through `marketing/llm.generate_image`, under the daily cap.

`<look>` is a season name from `seasons.THEMES`, or `everyday` when no season is on.
"""

from __future__ import annotations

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

BASE_PROMPT = (
    "A softly lit, photorealistic {aspect} background photo for a second-hand baby shop's "
    "product poster in Nairobi, Kenya. {scene} The centre of the frame is a calm, uncluttered, "
    "slightly out-of-focus area where a product photo will be placed later, so keep detail "
    "toward the edges and the top. Shallow depth of field, warm natural light, clean and "
    "modern. Strictly no products, no baby gear, no toys, no furniture in the centre, no "
    "people or hands, no animals, no text, letters, numbers, logos, watermarks or price tags."
)

SCENES: dict[str, str] = {
    EVERYDAY: "A bright, airy nursery corner: pale wall, light wood floor, a soft knit throw "
              "and a potted plant at the edges.",
    "xmas": "A cosy living room at Christmas: warm fairy lights and a decorated tree softly "
            "blurred at the edges, red and gold baubles, a little greenery.",
    "new_year": "A festive New Year setting: soft gold bokeh lights, a few streamers and "
                "confetti at the edges, deep navy and gold tones.",
    "easter": "A spring morning scene: pastel wall, fresh flowers and a few pastel-painted "
              "eggs at the edges.",
    "mothers_day": "A gentle Mother's Day scene: soft pink tones, fresh flowers in a vase "
                   "at one edge, morning light through a window.",
    "fathers_day": "A relaxed Father's Day scene: soft blue tones, a wooden shelf and a "
                   "plant at the edges, calm morning light.",
    "back_to_school": "A tidy, cheerful study corner: a wall with a few colourful pencils "
                      "and notebooks at the far edges, bright daylight.",
    "black_friday": "A sleek, dark studio backdrop with soft gold rim lighting and subtle "
                    "bokeh at the edges.",
    "eid": "An elegant Eid evening: warm lantern light and a crescent-moon glow at the "
           "edges, deep green and gold tones.",
    "kenya": "A sunny Kenyan holiday mood: warm daylight, a hint of green, red and black "
             "fabric at the edges.",
    "offer": "A bright, cheerful studio backdrop: warm yellow and coral tones, soft "
             "shadows, a few paper streamers at the edges.",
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
    return BASE_PROMPT.format(aspect="portrait " + aspect, scene=SCENES[look])


def library(root: Path, look: str, aspect: str) -> list[Path]:
    """Scenes in the library for a look and aspect ratio, sorted by name."""
    folder = root / look / aspect_dir(aspect)
    if not folder.is_dir():
        return []
    return sorted(p for p in folder.iterdir() if p.suffix.lower() in set(SUFFIXES.values()))


def pick(root: Path, season: str | None, fmt: str, code: str) -> Path | None:
    """The scene for one asset: stable per listing code, None if the library is empty."""
    scenes = library(root, look_for(season), ASPECTS[fmt])
    if not scenes:
        return None
    return scenes[zlib.crc32(code.encode()) % len(scenes)]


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
