"""The 9:16 Reel / TikTok video (ENGINE_SPEC Phase 2, "Video").

Built from the rendered TikTok frames (price and code on the first, the same
overlays as the stills), so the video always matches the approved graphics.
Each frame gets a slow zoom (alternating in and out, so the overlays line up at
every crossfade) and frames crossfade into each other. 1080x1920, 30 fps,
H.264 + a silent AAC track (no music: sound is added in each app's own library),
15 to 30 seconds.

Frames are drawn with Pillow (sub-pixel crops, so the zoom doesn't judder) and
piped to the ffmpeg binary bundled with `imageio-ffmpeg`.
"""

from __future__ import annotations

import subprocess  # nosec B404 - runs the bundled ffmpeg with fixed arguments
from collections.abc import Iterator, Sequence
from pathlib import Path

from PIL import Image

W, H, FPS = 1080, 1920, 30
FADE = 0.4  # seconds of crossfade between frames
ZOOM = 0.05  # 5% zoom per frame: stays inside the template's safe areas
MIN_SECONDS, MAX_SECONDS, PER_FRAME = 15.0, 30.0, 3.5
TIMEOUT = 300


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


def frames(stills: Sequence[Image.Image], fps: int = FPS) -> Iterator[Image.Image]:
    """Yield the video's frames: zoom per still, crossfade between stills."""
    seg = round(segment_seconds(len(stills)) * fps)
    fade = round(FADE * fps)
    for k, im in enumerate(stills):
        zoom_in = k % 2 == 0
        for i in range(fade if k else 0, seg):
            frame = _zoomed(im, i / (seg - 1), zoom_in)
            if k + 1 < len(stills) and i >= seg - fade:
                j = i - (seg - fade)
                nxt = _zoomed(stills[k + 1], j / (seg - 1), not zoom_in)
                frame = Image.blend(frame, nxt, (j + 1) / (fade + 1))
            yield frame


def ffmpeg_exe() -> str:
    """Path of the bundled ffmpeg binary."""
    import imageio_ffmpeg

    exe: str = imageio_ffmpeg.get_ffmpeg_exe()
    return exe


def render_reel(stills: Sequence[Path], out: Path, fps: int = FPS) -> Path:
    """Write the MP4 for these 9:16 stills (in order) to `out`.

    Raises:
        ReelError: no stills, an unreadable still, or ffmpeg failed.
    """
    try:
        images = [Image.open(p).convert("RGB").resize((W, H)) for p in stills]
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
