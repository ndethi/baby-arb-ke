"""Publish an approved listing to Instagram and the Facebook Page (ENGINE_SPEC Phase 3).

How images reach Instagram: the Content Publishing API only takes a public
image URL. Each image is first uploaded to the Facebook Page as an unpublished
photo; the Page's CDN URL for it is then handed to Instagram, and the same
photo IDs make up the Facebook post. No third-party image host.

What goes out: the rendered feed graphic plus up to MAX_PHOTOS raw photos,
each as a 4:5 JPEG (Instagram rejects other feed ratios and PNG), with the
IG/FB caption. Story and TikTok stay manual (the bot sends the files).

Each platform is tried, retried once on failure, and recorded in
`publications`. It never retries in a loop. Nothing publishes unless
META_PUBLISH_ENABLED is true and an admin approved the slot.
"""

from __future__ import annotations

import hashlib
import hmac
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import structlog
from PIL import Image, ImageOps
from sqlmodel import Session, select

from baby_arb.marketing.render.layout import load_layout
from baby_arb.posting.tables import Listing, Photo, Publication, Render, ScheduleRow

log = structlog.get_logger(__name__)

GRAPH = "https://graph.facebook.com/v23.0"
RUPLOAD = "https://rupload.facebook.com/ig-api-upload/v23.0"  # Reel bytes, no public URL
TIMEOUT = 120.0
MAX_PHOTOS = 4  # raw photos after the feed graphic (carousel limit is 10)
FEED_SIZE = (1080, 1350)
IG_CAPTION_MAX = 2200
PLATFORMS = ("facebook", "instagram")
REEL = "instagram reel"  # PublishResult key for the Reel (a soft failure)
REEL_WAIT_TRIES = 60  # x 3 s: Instagram processes video for up to ~3 minutes


class MetaError(RuntimeError):
    """A Graph API call failed."""


class MetaClient:
    """The few Graph API calls publishing needs, signed with appsecret_proof."""

    def __init__(self, token: str, page_id: str, ig_user_id: str, app_secret: str | None = None,
                 client: httpx.Client | None = None, sleep: Callable[[float], None] = time.sleep):
        self.page_id, self.ig_user_id = page_id, ig_user_id
        self._token = token
        self._secret = app_secret
        self._page_token: str | None = None
        self._http = client or httpx.Client(timeout=TIMEOUT)
        self._sleep = sleep

    def _auth(self, token: str) -> dict[str, str]:
        auth = {"access_token": token}
        if self._secret:
            auth["appsecret_proof"] = hmac.new(self._secret.encode(), token.encode(),
                                               hashlib.sha256).hexdigest()
        return auth

    def _as_page(self) -> str:
        """The Page's own token (Meta requires it for unpublished photos and Page posts)."""
        if self._page_token is None:
            body = self.call("GET", self.page_id, {"fields": "access_token"})
            if not body.get("access_token"):
                raise MetaError("no Page access token for the system user")
            self._page_token = str(body["access_token"])
        return self._page_token

    def call(self, method: str, path: str, data: dict[str, Any] | None = None,
             files: dict[str, Any] | None = None, as_page: bool = False) -> dict[str, Any]:
        """One Graph call; raises MetaError with Meta's message (never the token)."""
        url = f"{GRAPH}/{path}"
        auth = self._auth(self._as_page() if as_page else self._token)
        try:
            if method == "GET":
                resp = self._http.get(url, params={**(data or {}), **auth})
            else:
                resp = self._http.request(method, url, data={**(data or {}), **auth},
                                          files=files)
            body: dict[str, Any] = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise MetaError(f"{method} {path}: {type(exc).__name__}") from None
        if "error" in body or resp.status_code >= 400:
            err = body.get("error") or {}
            raise MetaError(f"{method} {path}: {err.get('message', resp.status_code)}")
        return body

    def upload_hidden_photo(self, path: Path) -> tuple[str, str]:
        """Upload to the Page unpublished; return (photo id, public CDN URL)."""
        with path.open("rb") as fh:
            body = self.call("POST", f"{self.page_id}/photos", data={"published": "false"},
                             files={"source": (path.name, fh, "image/jpeg")}, as_page=True)
        photo_id = str(body["id"])
        images = self.call("GET", photo_id, {"fields": "images"}, as_page=True).get("images") or []
        if not images:
            raise MetaError(f"photo {photo_id} has no image URL")
        best = max(images, key=lambda i: int(i.get("width", 0)))
        return photo_id, str(best["source"])

    def facebook_post(self, caption: str, photo_ids: Sequence[str]) -> tuple[str, str | None]:
        """Page post with the uploaded photos attached; returns (post id, permalink)."""
        data: dict[str, Any] = {"message": caption}
        for i, pid in enumerate(photo_ids):
            data[f"attached_media[{i}]"] = f'{{"media_fbid":"{pid}"}}'
        post_id = str(self.call("POST", f"{self.page_id}/feed", data, as_page=True)["id"])
        return post_id, self._permalink(post_id, "permalink_url", as_page=True)

    def _permalink(self, object_id: str, field: str, as_page: bool = False) -> str | None:
        """The public link of a post that already exists; None if Meta won't say.

        Never raises: the post is live by now, and an error here must not make the
        caller retry and post it a second time.
        """
        try:
            link = self.call("GET", object_id, {"fields": field}, as_page=as_page).get(field)
        except MetaError as exc:
            log.warning("meta_permalink_failed", object_id=object_id, error=str(exc))
            return None
        return str(link) if link else None

    def _wait_ready(self, container: str, tries: int = 10) -> None:
        for _ in range(tries):
            status = self.call("GET", container, {"fields": "status_code"}).get("status_code")
            if status in (None, "FINISHED"):
                return
            if status in ("ERROR", "EXPIRED"):
                raise MetaError(f"container {container} {status}")
            self._sleep(3)
        raise MetaError(f"container {container} not ready")

    def instagram_post(self, caption: str, image_urls: Sequence[str]) -> tuple[str, str | None]:
        """Single image or carousel; returns (media id, permalink)."""
        ig = self.ig_user_id
        if len(image_urls) == 1:
            container = str(self.call("POST", f"{ig}/media",
                                      {"image_url": image_urls[0], "caption": caption})["id"])
        else:
            children = [str(self.call("POST", f"{ig}/media",
                                      {"image_url": u, "is_carousel_item": "true"})["id"])
                        for u in image_urls]
            for child in children:
                self._wait_ready(child)
            container = str(self.call("POST", f"{ig}/media",
                                      {"media_type": "CAROUSEL", "children": ",".join(children),
                                       "caption": caption})["id"])
        self._wait_ready(container)
        media_id = str(self.call("POST", f"{ig}/media_publish", {"creation_id": container})["id"])
        return media_id, self._permalink(media_id, "permalink")

    def edit_facebook_caption(self, post_id: str, message: str) -> None:
        """Replace a Page post's text (Instagram's API can't edit captions)."""
        self.call("POST", post_id, {"message": message}, as_page=True)

    def instagram_reel(self, caption: str, video: Path) -> tuple[str, str | None]:
        """Upload an MP4 straight to Instagram (resumable upload) and publish it as a Reel.

        share_to_feed is off: the carousel already sits in the grid; the Reel shows
        in the Reels tab and to non-followers.
        """
        ig = self.ig_user_id
        body = self.call("POST", f"{ig}/media", {"media_type": "REELS",
                                                 "upload_type": "resumable",
                                                 "caption": caption, "share_to_feed": "false"})
        container = str(body["id"])
        uri = str(body.get("uri") or f"{RUPLOAD}/{container}")
        data = video.read_bytes()
        try:
            resp = self._http.post(uri, content=data, headers={
                "Authorization": f"OAuth {self._token}", "offset": "0",
                "file_size": str(len(data))})
            ok = resp.status_code < 400 and resp.json().get("success", True)
        except (httpx.HTTPError, ValueError) as exc:
            raise MetaError(f"reel upload: {type(exc).__name__}") from None
        if not ok:
            raise MetaError(f"reel upload refused ({resp.status_code})")
        self._wait_ready(container, tries=REEL_WAIT_TRIES)
        media_id = str(self.call("POST", f"{ig}/media_publish", {"creation_id": container})["id"])
        return media_id, self._permalink(media_id, "permalink")

    def delete(self, object_id: str, platform: str) -> None:
        """Delete a Page post or Instagram media (used to clean up test posts)."""
        self.call("DELETE", object_id, as_page=platform == "facebook")


# --------------------------------------------------------------------------- images

def to_feed_jpeg(src: Path, out: Path) -> Path:
    """A 1080x1350 (4:5) JPEG copy, centre-cropped, for Instagram's feed."""
    out.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(src) as im:
        fitted = ImageOps.fit(ImageOps.exif_transpose(im).convert("RGB"), FEED_SIZE)
        fitted.save(out, "JPEG", quality=90)
    return out


def post_images(session: Session, listing: Listing, out_dir: Path) -> list[Path]:
    """Feed graphic (latest round) plus up to MAX_PHOTOS raw photos, as 4:5 JPEGs."""
    feed = session.exec(select(Render).where(
        Render.listing_code == listing.code, Render.round == listing.round,
        Render.asset == "feed")).first()
    if feed is None or not Path(feed.path).is_file():
        raise MetaError(f"{listing.code} has no rendered feed graphic")
    photos = {p.n: Path(p.path) for p in session.exec(
        select(Photo).where(Photo.listing_code == listing.code)).all()}
    order = load_layout(listing.layout, sorted(photos)).photo_order  # admin's order, hero first
    sources = [Path(feed.path)] + [photos[n] for n in order if photos[n].is_file()][:MAX_PHOTOS]
    return [to_feed_jpeg(src, out_dir / f"{i:02d}.jpg") for i, src in enumerate(sources)]


# --------------------------------------------------------------------------- publish

@dataclass
class PublishResult:
    """What happened on each platform."""

    live: list[Publication] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)  # platform -> error

    @property
    def any_live(self) -> bool:
        """At least one platform has the post."""
        return bool(self.live)


def _twice(fn: Callable[[], tuple[str, str | None]]) -> tuple[str, str | None]:
    """Run a post function, retrying once on MetaError.

    Safe only because every post function's last fallible step is the publish call
    itself: the permalink lookup after it never raises (`_permalink`), so a retry
    only happens when nothing was published.
    """
    try:
        return fn()
    except MetaError as first:
        log.warning("meta_publish_retry", error=str(first))
        return fn()


def publish_listing(session: Session, meta: MetaClient, listing: Listing,
                    row: ScheduleRow | None, out_dir: Path,
                    reel: Path | None = None) -> PublishResult:
    """Publish one listing to the Page and Instagram (and its Reel); record every outcome.

    Posts already LIVE for this schedule row are skipped, so a second run
    never double-posts.
    """
    result = PublishResult()
    channels = set(row.channels.split(",")) if row else set(PLATFORMS)
    done = {(p.platform, p.kind) for p in session.exec(select(Publication).where(
        Publication.listing_code == listing.code, Publication.status == "LIVE",
        Publication.schedule_id == (row.id if row else None))).all()}
    wanted = [p for p in PLATFORMS if p in channels and (p, "feed") not in done]
    caption = (listing.caption_ig or listing.title or listing.code)[:IG_CAPTION_MAX]
    if reel is not None and "instagram" in channels and ("instagram", "reel") not in done:
        _publish_reel(session, meta, listing, row, caption, reel, result)
    if not wanted:
        return result
    try:
        images = post_images(session, listing, out_dir)
        uploaded = [meta.upload_hidden_photo(p) for p in images]
    except MetaError as exc:
        for platform in wanted:
            result.failed[platform] = str(exc)
            session.add(Publication(listing_code=listing.code, schedule_id=row.id if row else None,
                                    platform=platform, kind="feed", status="FAILED",
                                    error=str(exc)))
        session.commit()
        return result
    calls = {
        "facebook": lambda: meta.facebook_post(caption, [pid for pid, _ in uploaded]),
        "instagram": lambda: meta.instagram_post(caption, [url for _, url in uploaded]),
    }
    for platform in wanted:
        pub = Publication(listing_code=listing.code, schedule_id=row.id if row else None,
                          platform=platform, kind="feed", status="LIVE")
        try:
            pub.post_id, pub.url = _twice(calls[platform])
            result.live.append(pub)
        except MetaError as exc:
            pub.status, pub.error = "FAILED", str(exc)
            result.failed[platform] = str(exc)
        session.add(pub)
        session.commit()
    return result


def _publish_reel(session: Session, meta: MetaClient, listing: Listing,
                  row: ScheduleRow | None, caption: str, reel: Path,
                  result: PublishResult) -> None:
    pub = Publication(listing_code=listing.code, schedule_id=row.id if row else None,
                      platform="instagram", kind="reel", status="LIVE")
    try:
        pub.post_id, pub.url = _twice(lambda: meta.instagram_reel(caption, reel))
        result.live.append(pub)
    except MetaError as exc:
        pub.status, pub.error = "FAILED", str(exc)
        result.failed[REEL] = str(exc)
    session.add(pub)
    session.commit()


def make_meta(settings: Any) -> MetaClient | None:
    """A client when publishing is switched on and every Meta value is set, else None."""
    if not getattr(settings, "meta_publish_enabled", False):
        return None
    token, page, ig = (settings.meta_system_user_token, settings.meta_page_id,
                       settings.meta_ig_user_id)
    if not (token and page and ig):
        log.warning("meta_publish_enabled_but_not_configured")
        return None
    return MetaClient(token, page, ig, settings.meta_app_secret)


def make_inbox(settings: Any) -> MetaClient | None:
    """A client for the inbox bridge when INBOX_ENABLED and every Meta value is set.

    Separate from `make_meta` so DMs can be read with publishing switched off.
    """
    if not getattr(settings, "inbox_enabled", False):
        return None
    token, page, ig = (settings.meta_system_user_token, settings.meta_page_id,
                       settings.meta_ig_user_id)
    if not (token and page and ig):
        log.warning("inbox_enabled_but_not_configured")
        return None
    return MetaClient(token, page, ig, settings.meta_app_secret)
