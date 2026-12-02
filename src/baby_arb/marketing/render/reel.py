"""The 9:16 Reel / TikTok video (ENGINE_SPEC Phase 2, "Video").

Built from the rendered TikTok frames (price and code on the first, the same
overlays as the stills), so the video always matches the approved graphics.
Each frame gets a slow zoom (alternating in and out) and the next frame pushes
in from the right (an eased slide, like a swipe). 1080x1920, 30 fps,
H.264 + a silent AAC track (no music: sound is added in each app's own library),
15 to 30 seconds.

Frames are drawn with Pillow (sub-pixel crops, so the zoom doesn't judder) and
piped to the ffmpeg binary bundled with `imageio-ffmpeg`.

Layered shots (studio template): each frame comes as a photo layer, a fixed
"chrome" layer (shading, logo, code) and a text layer. Only the photo zooms;
the chrome stays put while the shots slide under it; the text slides up and
fades in once the slide into its shot is over. A shot without layers
(the end card, or a classic-template still) just zooms.
"""

from __future__ import annotations

import subprocess  # nosec B404 - runs the bundled ffmpeg with fixed arguments
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

W, H, FPS = 1080, 1920, 30
FADE = 0.4  # seconds of transition (slide) between frames
ZOOM = 0.05  # 5% zoom per frame: stays inside the template's safe areas
MIN_SECONDS, MAX_SECONDS, PER_FRAME = 15.0, 30.0, 3.5
TIMEOUT = 300
TEXT_IN = 0.6  # seconds for the text layer to slide in
TEXT_RISE = 70  # pixels the text layer rises while it fades in


class ReelError(RuntimeError):
    """The video could not be made."""


def segment_seconds(n: int) -> float:
    """Seconds per frame so the whole video lands in 15-30 s."""
    if n < 1:
        raise ReelError("no frames")
    per = max(PER_FRAME, (MIN_SECONDS + (n - 1) * FADE) / n)
    return min(per, (MAX_SECONDS + (n - 1) * FADE) / n)


def _zoomed(im: Image.Image, progress: float, zoom_in: bool) -> Image.Image:
    z = 1 + ZOOM * (progress if zoom_in else 1 - progress)
    w, h = W / z, H / z
    x0, y0 = (W - w) / 2, (H - h) / 2
    return im.resize((W, H), Image.Resampling.BILINEAR, box=(x0, y0, x0 + w, y0 + h))


@dataclass(frozen=True)
class Shot:
    """One segment of the video: a photo layer and an optional text layer."""

    base: Image.Image
    chrome: Image.Image | None = None
    text: Image.Image | None = None


def _ease(t: float) -> float:
    """Ease-out cubic on 0..1."""
    t = max(0.0, min(1.0, t))
    return 1 - (1 - t) ** 3


def text_at(text: Image.Image, seconds: float) -> Image.Image:
    """The text layer `seconds` into its shot: risen and faded in, then still."""
    e = _ease(seconds / TEXT_IN)
    if e >= 1:
        return text
    out = Image.new("RGBA", text.size, (0, 0, 0, 0))
    out.paste(text, (0, round(TEXT_RISE * (1 - e))))
    out.putalpha(out.getchannel("A").point(lambda v: round(v * e)))
    return out


def _shot_frame(shot: Shot, i: int, seg: int, zoom_in: bool, fps: int,
                text_from: int) -> Image.Image:
    """The photo (zoomed) with its text, without the chrome."""
    frame = _zoomed(shot.base, i / (seg - 1), zoom_in)
    if shot.text is None or i < text_from:
        return frame
    rgba = frame.convert("RGBA")
    rgba.alpha_composite(text_at(shot.text, (i - text_from) / fps))
    return rgba.convert("RGB")


def _slide(out: Image.Image, nxt: Image.Image, progress: float) -> Image.Image:
    """`nxt` pushes `out` off to the left; progress 0..1, eased."""
    offset = round(W * _ease(progress))
    frame = Image.new("RGB", (W, H))
    frame.paste(out, (-offset, 0))
    frame.paste(nxt, (W - offset, 0))
    return frame


def _with_chrome(frame: Image.Image, chrome: Image.Image | None,
                 opacity: float = 1.0) -> Image.Image:
    if chrome is None or opacity <= 0:
        return frame
    layer = chrome
    if opacity < 1:
        layer = chrome.copy()
        layer.putalpha(chrome.getchannel("A").point(lambda v: round(v * opacity)))
    rgba = frame.convert("RGBA")
    rgba.alpha_composite(layer)
    return rgba.convert("RGB")


def frames(stills: Sequence[Image.Image | Shot], fps: int = FPS) -> Iterator[Image.Image]:
    """Yield the video's frames: zoom per shot, text in, slide between shots."""
    shots = [s if isinstance(s, Shot) else Shot(s) for s in stills]
    seg = round(segment_seconds(len(shots)) * fps)
    fade = round(FADE * fps)
    for k, shot in enumerate(shots):
        zoom_in = k % 2 == 0
        text_from = fade if k else 0  # text waits until the slide in is over
        for i in range(fade if k else 0, seg):
            frame = _shot_frame(shot, i, seg, zoom_in, fps, text_from)
            opacity = 1.0
            if k + 1 < len(shots) and i >= seg - fade:
                j = i - (seg - fade)
                nxt = shots[k + 1]
                frame = _slide(frame, _shot_frame(nxt, j, seg, not zoom_in, fps, fade),
                               (j + 1) / (fade + 1))
                if nxt.chrome is None:  # into the end card: the logo bar fades out
                    opacity = 1 - (j + 1) / (fade + 1)
            yield _with_chrome(frame, shot.chrome, opacity)


def ffmpeg_exe() -> str:
    """Path of the bundled ffmpeg binary."""
    import imageio_ffmpeg

    exe: str = imageio_ffmpeg.get_ffmpeg_exe()
    return exe


def _load(still: Path | tuple[Path, Path, Path]) -> Shot:
    if isinstance(still, tuple):
        base, chrome, text = still
        return Shot(Image.open(base).convert("RGB").resize((W, H)),
                    Image.open(chrome).convert("RGBA").resize((W, H)),
                    Image.open(text).convert("RGBA").resize((W, H)))
    return Shot(Image.open(still).convert("RGB").resize((W, H)))


def render_reel(stills: Sequence[Path | tuple[Path, Path, Path]], out: Path,
                fps: int = FPS) -> Path:
    """Write the MP4 for these 9:16 shots (in order) to `out`.

    Args:
        stills: Each a finished still, or (photo, chrome, text) layers.
        out: The MP4 to write.
        fps: Frames per second.

    Raises:
        ReelError: no stills, an unreadable still, or ffmpeg failed.
    """
    try:
        images = [_load(p) for p in stills]
    except OSError as exc:
        raise ReelError(f"can't read frames: {exc}") from None
    if not images:
        raise ReelError("no frames")
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".part.mp4")
    cmd = [ffmpeg_exe(), "-y", "-loglevel", "error",
           "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(fps), "-i", "-",
           "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-shortest",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", str(tmp)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)  # nosec B603
    if proc.stdin is None or proc.stderr is None:  # pragma: no cover - set by PIPE
        raise ReelError("ffmpeg didn't start")
    try:
        for frame in frames(images, fps):
            proc.stdin.write(frame.tobytes())
        proc.stdin.close()
        err = proc.stderr.read()  # -loglevel error: small, can't fill the pipe
        proc.wait(timeout=TIMEOUT)
    except (BrokenPipeError, subprocess.TimeoutExpired) as exc:
        proc.kill()
        tmp.unlink(missing_ok=True)
        raise ReelError(f"ffmpeg stopped: {type(exc).__name__}") from None
    if proc.returncode != 0:
        tmp.unlink(missing_ok=True)
        raise ReelError(f"ffmpeg failed: {err.decode(errors='replace')[-300:]}")
    tmp.replace(out)
    return out
