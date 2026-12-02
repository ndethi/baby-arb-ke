"""`baby-arb mkt cal tick`: the every-5-minutes calendar job (ENGINE_SPEC section 4).

One run:
1. Due slots: each QUEUED post whose slot time has come is handled once
   (`reminded_at`). With a publisher (Phase 3, META_PUBLISH_ENABLED) it goes to
   Instagram and the Page, the listing goes LIVE and the bot replies with links;
   the story and TikTok files follow for posting by hand. Test listings, a
   failed platform, or no publisher fall back to the Phase 1 reminder.
2. MISSED: a post not marked posted within 2 hours of its reminder becomes MISSED
   and the bot asks whether to re-slot it.
3. Scheduled messages, each at most once per day (bot_state keys):
   Mon 08:00 week view · daily 18:30 tomorrow's queue · Wed 18:00 drop
   nudge (only if the drop is under half full) · Sun 16:00 review prompt.

Idempotent: running it twice never double-reminds or double-sends. Sends
nothing when there is nothing to say, and nothing at all while /pause is on.
Messages go only to the ops chat through the allow-listed sender.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol
from zoneinfo import ZoneInfo

import structlog
from sqlmodel import Session, col, select

from baby_arb.marketing.calendar import CalendarConfig, format_week, week_view
from baby_arb.marketing.states import move_listing, move_schedule
from baby_arb.marketing.tiktok import DAILY_DRAFTS, TIKTOK_VIDEO, TikTokClient, TikTokError
from baby_arb.posting.store import get_flag, is_paused, set_flag
from baby_arb.posting.tables import Listing, Publication, Render, ScheduleRow, as_utc

log = structlog.get_logger(__name__)
DRAFT_WINDOW = timedelta(hours=24)
NAIROBI = ZoneInfo("Africa/Nairobi")

if TYPE_CHECKING:
    from baby_arb.marketing.publish import MetaClient

MISSED_AFTER = timedelta(hours=2)
ALBUM_LIMIT = 10


class Notifier(Protocol):
    """What tick needs from the Telegram sender (OpsSender implements it)."""

    def send_message(
        self, chat_id: int, text: str, reply_markup: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Send text."""
        ...

    def send_media_group(
        self, chat_id: int, paths: Sequence[Path], caption: str | None = None
    ) -> list[dict[str, Any]]:
        """Send an album."""
        ...

    def send_video(self, chat_id: int, path: Path, caption: str | None = None) -> dict[str, Any]:
        """Send one MP4."""
        ...


@dataclass(frozen=True)
class Digest:
    """A scheduled message: weekday (None = daily), local time and builder name."""

    key: str
    weekday: int | None
    at: time


DIGESTS = (
    Digest("monday_week", 0, time(8, 0)),
    Digest("daily_tomorrow", None, time(18, 30)),
    Digest("wednesday_drop", 2, time(18, 0)),
    Digest("sunday_review", 6, time(16, 0)),
)


def buttons(*rows: list[tuple[str, str]]) -> dict[str, Any]:
    """Inline keyboard markup from rows of (label, callback_data)."""
    return {"inline_keyboard": [[{"text": t, "callback_data": d} for t, d in row]
                                for row in rows]}


def _assets(session: Session, listing: Listing, skip: frozenset[str] = frozenset({"reel"})
            ) -> list[Path]:
    rows = session.exec(
        select(Render).where(Render.listing_code == listing.code, Render.round == listing.round)
        .order_by(col(Render.id))
    ).all()
    return [Path(r.path) for r in rows
            if r.asset not in skip and Path(r.path).is_file()][:ALBUM_LIMIT]


def _remind(session: Session, cfg: CalendarConfig, notifier: Notifier, chat: int,
            row: ScheduleRow, now: datetime) -> str:
    listing = session.get(Listing, row.listing_code)
    if listing is None:  # pragma: no cover - FK guarantees it
        return f"{row.listing_code}: listing missing"
    local = as_utc(row.slot_at).astimezone(cfg.tz)
    assets = _assets(session, listing)
    if assets:
        notifier.send_media_group(chat, assets, caption=f"{listing.code} · files to post")
    if listing.caption_ig:
        notifier.send_message(chat, f"IG + FB caption ({listing.code}):\n\n{listing.caption_ig}")
    if listing.caption_tiktok:
        notifier.send_message(chat, f"TikTok caption ({listing.code}):\n\n{listing.caption_tiktok}")
    notifier.send_message(
        chat,
        f"⏰ Time to post {listing.code} ({row.kind}, {local:%a %H:%M}).\n"
        "IG + FB: feed graphic in Business Suite, story to Stories. "
        "TikTok: the frames as a photo post, sound from TikTok's library.\n"
        f"Then tap Posted or reply 'posted {listing.code}'.",
        reply_markup=buttons([("✅ Posted", f"a:posted:{listing.code}")]),
    )
    row.reminded_at = now
    session.add(row)
    session.commit()
    return f"reminded {listing.code}"


def _publish(session: Session, cfg: CalendarConfig, notifier: Notifier, chat: int,
             row: ScheduleRow, now: datetime, meta: MetaClient, assets_dir: Path,
             reels: bool = False, tiktok: TikTokClient | None = None) -> str:
    """Publish a due slot; a failed feed post sends the files for manual posting.

    The Reel is extra: if it can't be made or published, the post still goes
    live and the MP4 (when there is one) comes with the manual files. Any other
    error after the slot is claimed sends the files and a warning straight away.
    """
    listing = session.get(Listing, row.listing_code)
    if listing is None:  # pragma: no cover - FK guarantees it
        return f"{row.listing_code}: listing missing"
    code = listing.code
    row.reminded_at = now  # claim the slot first: a second tick never double-posts
    session.add(row)
    session.commit()
    try:
        return _publish_claimed(session, cfg, notifier, chat, row, now, meta, assets_dir,
                                listing, reels, tiktok)
    except Exception as exc:  # the slot is claimed; the admin must hear now
        # Anything unexpected (a missing photo, no ffmpeg, a bug) used to end the tick
        # silently with the slot claimed, so the admin only heard 2 hours later as MISSED.
        session.rollback()
        reason = f"{type(exc).__name__}: {exc}"[:200]
        log.error("publish_crashed", code=code, error=type(exc).__name__)
        try:
            _remind(session, cfg, notifier, chat, row, now)
            notifier.send_message(chat, f"⚠️ {code}: publishing stopped with an error "
                                  f"({reason}). The files are above to post by hand; "
                                  f"tap Posted when it's up.")
        except Exception as notify_exc:  # never stop the tick loop
            log.error("publish_crash_notify_failed", code=code,
                      error=type(notify_exc).__name__)
        return f"publish error {code}"


def _publish_claimed(session: Session, cfg: CalendarConfig, notifier: Notifier, chat: int,
                     row: ScheduleRow, now: datetime, meta: MetaClient, assets_dir: Path,
                     listing: Listing, reels: bool,
                     tiktok: TikTokClient | None) -> str:
    """The publishing work after the slot is claimed (see `_publish`)."""
    from baby_arb.marketing.pipeline import FlowError, reel_for
    from baby_arb.marketing.publish import REEL, publish_listing
    from baby_arb.marketing.render.reel import ReelError

    reel: Path | None = None
    notes: list[str] = []
    if reels:
        try:
            reel = reel_for(session, listing, assets_dir)
        except (FlowError, ReelError) as exc:
            notes.append(f"No Reel this time ({exc}).")
    result = publish_listing(session, meta, listing, row,
                             assets_dir / "ready" / listing.code / "publish", reel=reel)
    lines = [f"{p.platform.title()}{' Reel' if p.kind == 'reel' else ''}: {p.url or p.post_id}"
             for p in result.live]
    if REEL in result.failed:
        notes.append(f"The Reel didn't publish ({result.failed.pop(REEL)}); "
                     "post the MP4 above by hand.")
    if result.failed:
        _remind(session, cfg, notifier, chat, row, now)
        failed = ", ".join(f"{k} ({v})" for k, v in result.failed.items())
        done = "\n".join(lines)
        notifier.send_message(chat, f"⚠️ {listing.code}: couldn't publish to {failed}. "
                              "The files are above to post by hand."
                              + (f"\nAlready live:\n{done}" if lines else ""))
        return f"publish failed {listing.code}"
    move_schedule(session, row, "POSTED", "system", "published")
    row.posted_at = now
    move_listing(session, listing, "LIVE", "system", "published")
    listing.live_at = as_utc(now)  # listings columns keep no timezone: store UTC
    session.commit()
    manual = _assets(session, listing, skip=frozenset({"feed", "reel", TIKTOK_VIDEO}))
    if manual:
        notifier.send_media_group(chat, manual, caption=f"{listing.code} · story + TikTok")
    on_tiktok = "tiktok" in row.channels.split(",")
    drafts = tiktok is not None and on_tiktok
    if on_tiktok and not drafts:
        video = _tiktok_video(session, listing, assets_dir) if reels else None
        if video is not None:
            notifier.send_video(chat, video, caption=f"{listing.code} · video for TikTok")
    if listing.caption_tiktok:
        notifier.send_message(chat, f"TikTok caption ({listing.code}):\n\n"
                              f"{listing.caption_tiktok}")
    notifier.send_message(chat, f"📣 {listing.code} is live.\n" + "\n".join(lines + notes)
                          + ("\nThe story is above to post by hand; the TikTok draft follows."
                             if drafts else "\nStory and TikTok are above to post by hand."),
                          reply_markup=buttons([("💰 Sold", f"a:sold:{listing.code}")]))
    if drafts and tiktok is not None:
        session.add(Publication(listing_code=listing.code, schedule_id=row.id,
                                platform="tiktok", kind="draft", status="WAITING",
                                published_at=as_utc(now)))
        session.commit()
        _tiktok_drafts(session, notifier, chat, now, tiktok, assets_dir, announce=True)
    return f"published {listing.code}"


def _tiktok_video(session: Session, listing: Listing, assets_dir: Path) -> Path | None:
    from baby_arb.marketing.pipeline import FlowError, tiktok_video_for
    from baby_arb.marketing.render.reel import ReelError

    try:
        return tiktok_video_for(session, listing, assets_dir)
    except (FlowError, ReelError) as exc:
        log.warning("tiktok_video_failed", code=listing.code, error=str(exc))
        return None


def drafts_sent_since(session: Session, since: datetime) -> int:
    """TikTok drafts uploaded since a time (TikTok caps pending drafts per 24 h)."""
    return len(session.exec(select(Publication).where(
        Publication.platform == "tiktok", Publication.kind == "draft",
        Publication.status == "LIVE", Publication.published_at > since)).all())


def send_draft_now(session: Session, code: str, tiktok: TikTokClient, assets_dir: Path,
                   now: datetime) -> str:
    """Upload one listing's clean video to the TikTok inbox now (admin's manual command).

    Counts toward the 24-hour cap like queued drafts and is recorded the same way.
    Nothing is posted publicly: TikTok only notifies the creator.

    Raises:
        TikTokError: the cap is reached, there is no video, or TikTok refused.
    """
    listing = session.get(Listing, code.upper())
    if listing is None:
        raise TikTokError(f"no listing {code}")
    if drafts_sent_since(session, as_utc(now) - DRAFT_WINDOW) >= DAILY_DRAFTS:
        raise TikTokError(f"{DAILY_DRAFTS} TikTok drafts already sent in the last 24 hours")
    video = _tiktok_video(session, listing, assets_dir)
    if video is None:
        raise TikTokError(f"no TikTok video could be made for {listing.code}")
    publish_id = tiktok.upload_draft(video)
    session.add(Publication(listing_code=listing.code, platform="tiktok", kind="draft",
                            post_id=publish_id, status="LIVE", published_at=as_utc(now)))
    session.commit()
    return publish_id


def _tiktok_drafts(session: Session, notifier: Notifier, chat: int, now: datetime,
                   tiktok: TikTokClient, assets_dir: Path, announce: bool = False) -> list[str]:
    """Send waiting TikTok drafts, oldest first, while under TikTok's 24-hour cap.

    A failed upload sends the video for posting by hand. With `announce`, drafts
    still waiting get a message saying when they will go.
    """
    since = as_utc(now) - DRAFT_WINDOW
    sent = list(session.exec(select(Publication).where(
        Publication.platform == "tiktok", Publication.kind == "draft",
        Publication.status == "LIVE", Publication.published_at > since)).all())
    waiting = list(session.exec(select(Publication).where(
        Publication.platform == "tiktok", Publication.kind == "draft",
        Publication.status == "WAITING").order_by(col(Publication.id))).all())
    done: list[str] = []
    for pub in waiting:
        if len(sent) >= DAILY_DRAFTS:
            break
        listing = session.get(Listing, pub.listing_code)
        video = _tiktok_video(session, listing, assets_dir) if listing is not None else None
        if listing is None or video is None:
            pub.status, pub.error = "FAILED", "no video"
            session.add(pub)
            session.commit()
            notifier.send_message(chat, f"⚠️ {pub.listing_code}: no TikTok video could be made; "
                                  "post the photos by hand.")
            continue
        try:
            pub.post_id = tiktok.upload_draft(video)
            pub.status, pub.published_at = "LIVE", as_utc(now)
            sent.append(pub)
            done.append(f"tiktok draft {pub.listing_code}")
            notifier.send_message(chat, f"📥 {pub.listing_code}: the TikTok draft is in your "
                                  "TikTok inbox. Open TikTok's notification, add a sound, paste "
                                  "the caption, and post.")
        except TikTokError as exc:
            pub.status, pub.error = "FAILED", str(exc)
            done.append(f"tiktok draft failed {pub.listing_code}")
            notifier.send_video(chat, video, caption=f"{pub.listing_code} · video for TikTok")
            notifier.send_message(chat, f"⚠️ {pub.listing_code}: the TikTok draft didn't go "
                                  f"({exc}). The video is above to post by hand.")
        session.add(pub)
        session.commit()
    if announce:
        still = [p for p in waiting if p.status == "WAITING"]
        if still:
            oldest = min(as_utc(p.published_at) for p in sent)
            at = (oldest + DRAFT_WINDOW).astimezone(NAIROBI).strftime("%a %H:%M")
            codes = ", ".join(p.listing_code for p in still)
            notifier.send_message(chat, f"⏳ TikTok takes {DAILY_DRAFTS} drafts a day. "
                                  f"{codes} will go to your TikTok inbox from about {at}.")
    return done


def _miss(session: Session, notifier: Notifier, chat: int, row: ScheduleRow) -> str:
    move_schedule(session, row, "MISSED", "system", "not marked posted within 2 h")
    session.commit()
    notifier.send_message(
        chat,
        f"⌛ {row.listing_code} wasn't marked posted. Re-slot it to the next free "
        f"{row.kind} slot, or skip?",
        reply_markup=buttons([("🕒 Re-slot", f"a:reslot:{row.listing_code}"),
                              ("⏭ Skip", f"a:skip:{row.listing_code}"),
                              ("✅ It was posted", f"a:posted:{row.listing_code}")]),
    )
    return f"missed {row.listing_code}"


def _rows_on(session: Session, cfg: CalendarConfig, day: datetime) -> list[ScheduleRow]:
    start = datetime.combine(day.date(), time.min, tzinfo=cfg.tz)
    end = start + timedelta(days=1)
    return list(session.exec(
        select(ScheduleRow).where(
            col(ScheduleRow.status).in_(("PROPOSED", "QUEUED")),
            ScheduleRow.slot_at >= start, ScheduleRow.slot_at < end,
        ).order_by(col(ScheduleRow.slot_at))
    ).all())


def build_digest(key: str, session: Session, cfg: CalendarConfig, now: datetime) -> str | None:
    """Text for a scheduled message, or None when there is nothing to say."""
    local = now.astimezone(cfg.tz)
    if key == "monday_week":
        statuses = week_view(session, cfg, local.date())
        return format_week(statuses) if statuses else None
    if key == "daily_tomorrow":
        tomorrow = local + timedelta(days=1)
        rows = _rows_on(session, cfg, tomorrow)
        slots = [s for s in week_view(session, cfg, tomorrow.date())
                 if s.slot.at.date() == tomorrow.date()]
        if not rows and not slots:
            return None
        lines = [f"Tomorrow ({tomorrow:%a %d %b}):"]
        for r in rows:
            at = as_utc(r.slot_at).astimezone(cfg.tz)
            state = "approved" if r.status == "QUEUED" else "awaiting approval"
            lines.append(f"• {at:%H:%M} {r.kind}: {r.listing_code} ({state})")
        for s in slots:
            if s.slot.free:
                lines.append(f"• {s.slot.at:%H:%M} {s.slot.kind}: {s.slot.free} of "
                             f"{s.slot.max} places empty")
        lines.append("Change anything tonight with move / skip.")
        return "\n".join(lines)
    if key == "wednesday_drop":
        drop_day = (local + timedelta(days=1)).date()
        drops = [s for s in week_view(session, cfg, drop_day)
                 if s.slot.kind == "drop" and s.slot.at.date() == drop_day]
        if not drops:
            return None
        slot = drops[0].slot
        if slot.filled * 2 >= slot.max:
            return None
        return (f"Drop tomorrow ({slot.at:%a %H:%M}): {slot.free} of {slot.max} slots still "
                "empty. Send photos to fill it.")
    if key == "sunday_review":
        return ("Sunday review: how did the week go? Note what sold, what didn't and any "
                "edits you kept repeating. /week shows next week's slots.")
    raise ValueError(f"unknown digest {key}")  # pragma: no cover


def _digests(session: Session, cfg: CalendarConfig, notifier: Notifier, chat: int,
             now: datetime) -> list[str]:
    local = now.astimezone(cfg.tz)
    done: list[str] = []
    for digest in DIGESTS:
        if digest.weekday is not None and local.weekday() != digest.weekday:
            continue
        if local.time() < digest.at:
            continue
        flag = f"sent:{digest.key}:{local.date().isoformat()}"
        if get_flag(session, flag):
            continue
        text = build_digest(digest.key, session, cfg, now)
        set_flag(session, flag, "1" if text else "0")
        session.commit()
        if text:
            notifier.send_message(chat, text)
            done.append(f"sent {digest.key}")
    return done


def tick(session: Session, cfg: CalendarConfig, notifier: Notifier, ops_chat_id: int,
         now: datetime, meta: MetaClient | None = None,
         assets_dir: Path = Path("assets"), reels: bool = False,
         tiktok: TikTokClient | None = None) -> list[str]:
    """Run one calendar tick. Returns what happened (empty when nothing did).

    With `meta` (publishing switched on), due posts are published; test listings
    still get the reminder. Seller details due for deletion are purged first.
    """
    from baby_arb.marketing.sellers import purge_due

    done: list[str] = purge_due(session, now)  # legal deadline: runs even when paused
    if is_paused(session):
        return done
    due = session.exec(
        select(ScheduleRow).where(
            ScheduleRow.status == "QUEUED",
            col(ScheduleRow.reminded_at).is_(None),
            ScheduleRow.slot_at <= now,
        ).order_by(col(ScheduleRow.slot_at))
    ).all()
    for row in due:
        listing = session.get(Listing, row.listing_code)
        if meta is not None and listing is not None and not listing.is_test:
            done.append(_publish(session, cfg, notifier, ops_chat_id, row, now, meta,
                                 assets_dir, reels, tiktok))
        else:
            done.append(_remind(session, cfg, notifier, ops_chat_id, row, now))
    late = session.exec(
        select(ScheduleRow).where(
            ScheduleRow.status == "QUEUED",
            col(ScheduleRow.reminded_at).is_not(None),
            col(ScheduleRow.reminded_at) <= now - MISSED_AFTER,
        )
    ).all()
    for row in late:
        done.append(_miss(session, notifier, ops_chat_id, row))
    if tiktok is not None:  # drafts that waited for TikTok's daily cap
        done += _tiktok_drafts(session, notifier, ops_chat_id, now, tiktok, assets_dir)
    done += _digests(session, cfg, notifier, ops_chat_id, now)
    return done
