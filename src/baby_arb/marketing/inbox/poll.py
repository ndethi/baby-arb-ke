"""Poll the Instagram and Facebook Page inboxes and keep one ops card per thread.

Graph GETs only: polling never messages a buyer. New buyer messages are sorted into
a tier and get a suggested reply on the card (step 5b, `tiers` and `drafts`); sending
is a separate admin tap (`send.py`). Buyer text is stored for the card and cleared
after TEXT_DAYS; it is never logged (logs carry counts and error types).

The first poll records a start time and ignores anything older, so switching
the bridge on does not flood the group with old threads.
"""

from __future__ import annotations

import contextlib
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Protocol
from zoneinfo import ZoneInfo

import structlog
from sqlmodel import Session, col, select

from baby_arb.marketing.inbox import drafts, tiers
from baby_arb.marketing.inbox.send import window_open
from baby_arb.marketing.publish import MetaClient, MetaError
from baby_arb.posting.store import get_flag, set_flag
from baby_arb.posting.tables import Conversation, InboxMessage, Listing, as_utc

log = structlog.get_logger(__name__)

PLATFORMS = ("instagram", "messenger")
LABEL = {"instagram": "Instagram", "messenger": "Facebook"}
SINCE_FLAG = "inbox_since"
THREADS_PER_POLL = 25
MESSAGES_PER_THREAD = 10
CARD_MESSAGES = 6
CARD_CHARS = 300
TEXT_DAYS = 60
NAIROBI = ZoneInfo("Africa/Nairobi")
CODE_RE = re.compile(r"(?<![A-Za-z0-9])([PL])[\s-]?0*(\d{1,4})(?![A-Za-z0-9])", re.IGNORECASE)


class InboxNotifier(Protocol):
    """The ops-group sender (OpsSender implements it)."""

    def send_message(
        self, chat_id: int, text: str, reply_markup: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Send text; returns Telegram's message object."""
        ...

    def edit_message_text(
        self, chat_id: int, message_id: int, text: str,
        reply_markup: dict[str, Any] | None = None,
    ) -> None:
        """Replace a message's text."""
        ...


@dataclass(frozen=True)
class Card:
    """A thread card: text plus inline buttons as (label, callback data) rows."""

    text: str
    buttons: list[list[tuple[str, str]]]

    def markup(self) -> dict[str, Any]:
        """Telegram reply_markup JSON."""
        return {"inline_keyboard": [[{"text": t, "callback_data": d} for t, d in row]
                                    for row in self.buttons]}


# --------------------------------------------------------------------------- parsing

def parse_time(value: str) -> datetime:
    """Graph's `2026-12-04T09:15:02+0000` as aware UTC."""
    return as_utc(datetime.strptime(value, "%Y-%m-%dT%H:%M:%S%z"))


def find_codes(text: str) -> list[str]:
    """Listing codes mentioned in `text`, normalised: "p7", "P 7", "P-0007" -> "P-0007"."""
    return [f"{m.group(1).upper()}-{int(m.group(2)):04d}" for m in CODE_RE.finditer(text)]


def detect_code(session: Session, texts: Sequence[str]) -> str | None:
    """The most recently mentioned code that is a real listing, else None."""
    for text in reversed(texts):
        for code in reversed(find_codes(text)):
            if session.get(Listing, code) is not None:
                return code
    return None


def _handle(sender: dict[str, Any]) -> str | None:
    if sender.get("username"):
        return f"@{sender['username']}"
    name = sender.get("name")
    return str(name) if name else None


# --------------------------------------------------------------------------- cards

def _ago(then: datetime, now: datetime) -> str:
    minutes = int((now - then).total_seconds() // 60)
    if minutes < 1:
        return "just now"
    if minutes < 60:
        return f"{minutes} min ago"
    if minutes < 48 * 60:
        return f"{minutes // 60} h ago"
    return f"{minutes // 1440} days ago"


def _listing_line(session: Session, code: str | None) -> str:
    if code is None:
        return "No listing code mentioned yet."
    listing = session.get(Listing, code)
    if listing is None:
        return f"About {code}"
    bits = [f"About {code}"]
    if listing.title:
        bits.append(listing.title)
    if listing.price is not None:
        bits.append(f"KES {listing.price:,}")
    bits.append(listing.status)
    return " · ".join(bits)


TIER_HEAD = {"T0": "💡 Ready answer (from the listing):",
             "T1": "✍️ Draft, check it before sending:"}


def _reply_lines(conv: Conversation, now: datetime, replies: bool) -> list[str]:
    """The suggestion and how to answer, under the messages."""
    lines: list[str] = []
    if conv.status != "DONE" and conv.suggestion and conv.tier in TIER_HEAD:
        lines += ["", TIER_HEAD[conv.tier], conv.suggestion]
    elif conv.status != "DONE" and conv.tier == "T2":
        lines += ["", "🙋 This one needs you (haggling, a problem, or no ready answer)."]
    elif conv.status != "DONE" and conv.tier == "T1":
        lines += ["", "✍️ No draft this time (model unavailable)."]
    if not replies:
        lines.append("Reply in the Instagram or Facebook app (sending from here is off).")
    elif not window_open(conv, now):
        lines.append("The 24-hour reply window has closed: answer in the app.")
    else:
        lines.append("Reply to this card to send your own text"
                     + (", or tap 📤 Send." if conv.suggestion else "."))
    return lines


def build_card(session: Session, conv: Conversation, now: datetime,
               replies: bool = False) -> Card:
    """The ops card for one thread: who, which listing, the last messages, the
    suggested reply and buttons. `replies`: sending is switched on."""
    rows = session.exec(
        select(InboxMessage).where(InboxMessage.conversation_id == conv.id)
        .order_by(col(InboxMessage.at).desc()).limit(CARD_MESSAGES + 1)
    ).all()
    shown = list(reversed(rows[:CARD_MESSAGES]))
    head = (f"💬 #{conv.id} {LABEL.get(conv.platform, conv.platform)} · "
            f"{conv.handle or 'unknown'}")
    if conv.status == "DONE":
        head += " · ✅ done"
    lines = [head, _listing_line(session, conv.listing_code), ""]
    if len(rows) > CARD_MESSAGES:
        lines.append("… earlier messages in the app")
    for msg in shown:
        who = "👤" if msg.direction == "in" else "🏪"
        when = as_utc(msg.at).astimezone(NAIROBI).strftime("%a %H:%M")
        body = msg.text if msg.text is not None else "(text deleted)"
        if not body and msg.has_attachment:
            body = "(photo or attachment)"
        if len(body) > CARD_CHARS:
            body = body[:CARD_CHARS] + "…"
        lines.append(f"{who} {when}  {body}")
    if conv.last_inbound_at is not None:
        lines += ["", f"Last from buyer {_ago(as_utc(conv.last_inbound_at), now)}."]
    lines += _reply_lines(conv, now, replies)
    row: list[tuple[str, str]] = []
    if (replies and conv.status != "DONE" and conv.suggestion and conv.tier in TIER_HEAD
            and window_open(conv, now)):
        row.append(("📤 Send", f"a:isend:{conv.id}-{conv.suggestion_seq}"))
    row.append(("↩️ Reopen", f"a:iopen:{conv.id}") if conv.status == "DONE"
               else ("✅ Done", f"a:idone:{conv.id}"))
    return Card("\n".join(lines), [row])


def set_status(session: Session, conv_id: int, status: str, now: datetime,
               replies: bool = False) -> Card | None:
    """Mark a thread OPEN or DONE (the card buttons); returns the new card, or None."""
    conv = session.get(Conversation, conv_id)
    if conv is None:
        return None
    conv.status = status
    session.add(conv)
    session.commit()
    return build_card(session, conv, now, replies)


def forget(session: Session, conv_id: int) -> str:
    """Delete a buyer's handle and message text on request (privacy policy, Kenya DPA).

    Rows and times stay so counts still add up; the thread is marked DONE.
    """
    conv = session.get(Conversation, conv_id)
    if conv is None:
        return f"No DM thread #{conv_id}."
    for msg in session.exec(select(InboxMessage)
                            .where(InboxMessage.conversation_id == conv_id)).all():
        msg.text = None
        session.add(msg)
    conv.handle, conv.status = None, "DONE"
    session.add(conv)
    session.commit()
    return f"🗑 Thread #{conv_id}: name and message text deleted."


def open_threads(session: Session, now: datetime) -> str:
    """/inbox: open threads, the one waiting longest on top."""
    convs = session.exec(
        select(Conversation).where(Conversation.status == "OPEN")
        .order_by(col(Conversation.last_inbound_at))
    ).all()
    if not convs:
        return "📭 No open DM threads."
    lines = [f"💬 {len(convs)} open DM thread{'s' if len(convs) != 1 else ''}:"]
    for conv in convs[:20]:
        when = _ago(as_utc(conv.last_inbound_at), now) if conv.last_inbound_at else "?"
        code = f" · {conv.listing_code}" if conv.listing_code else ""
        lines.append(f"• #{conv.id} {LABEL.get(conv.platform, conv.platform)} "
                     f"{conv.handle or 'unknown'}{code} · {when}")
    if len(convs) > 20:
        lines.append(f"… and {len(convs) - 20} more")
    lines.append("Tap ✅ Done on a card when a thread is handled. "
                 "A buyer asked to be deleted? /inbox forget <#>")
    return "\n".join(lines)


# --------------------------------------------------------------------------- polling

def _own_ids(meta: MetaClient) -> set[str]:
    return {meta.page_id, meta.ig_user_id}


def _later(current: datetime | None, at: datetime) -> datetime:
    return at if current is None or at > as_utc(current) else as_utc(current)


def _store_messages(session: Session, conv: Conversation, raw: Sequence[dict[str, Any]],
                    own: set[str], since: datetime) -> tuple[int, int]:
    """Insert unseen messages; returns (new inbound, new outbound)."""
    new_in = new_out = 0
    for item in raw:
        mid, created = item.get("id"), item.get("created_time")
        if not mid or not created:
            continue
        at = parse_time(created)
        if at < since:
            continue
        if session.exec(select(InboxMessage).where(InboxMessage.meta_mid == mid)).first():
            continue
        sender = item.get("from") or {}
        inbound = str(sender.get("id")) not in own
        if inbound and conv.handle is None:
            conv.handle = _handle(sender)
        if inbound and sender.get("id") and conv.buyer_id is None:
            conv.buyer_id = str(sender["id"])  # the Send API recipient (step 5b)
        session.add(InboxMessage(
            conversation_id=conv.id, meta_mid=str(mid), direction="in" if inbound else "out",
            text=item.get("message") or "", has_attachment=bool(item.get("attachments")),
            sent_by=None if inbound else "app", at=at))
        if inbound:
            new_in += 1
            conv.last_inbound_at = _later(conv.last_inbound_at, at)
        else:
            new_out += 1
            conv.last_outbound_at = _later(conv.last_outbound_at, at)
    return new_in, new_out


@dataclass(frozen=True)
class ReplyConfig:
    """What the poller needs for suggestions: the model, the pickup line, the switch."""

    completer: drafts.Completer | None = None
    pickup_line: str | None = None
    replies: bool = False


def unanswered(session: Session, conv: Conversation) -> list[InboxMessage]:
    """The buyer's messages since our last reply, oldest first."""
    q = select(InboxMessage).where(InboxMessage.conversation_id == conv.id) \
        .where(InboxMessage.direction == "in")
    if conv.last_outbound_at is not None:
        q = q.where(col(InboxMessage.at) > as_utc(conv.last_outbound_at))
    return list(session.exec(q.order_by(col(InboxMessage.at))).all())


def suggest(session: Session, conv: Conversation, cfg: ReplyConfig) -> None:
    """Set the thread's tier and suggested reply from the buyer's unanswered messages."""
    text = " ".join(m.text or "" for m in unanswered(session, conv))
    result = tiers.triage(session, text, conv.listing_code, cfg.pickup_line)
    reply = result.reply
    if result.tier == "T1" and cfg.completer is not None and conv.listing_code:
        listing = session.get(Listing, conv.listing_code)
        reply = drafts.draft_reply(listing, text, cfg.completer) if listing else None
    conv.tier, conv.suggestion = result.tier, reply
    conv.suggestion_seq += 1


def _show(session: Session, conv: Conversation, notifier: InboxNotifier, chat_id: int,
          now: datetime, fresh: bool, replies: bool = False) -> None:
    """Post a new card (`fresh`: the buyer wrote, so the group gets a notification) or
    edit the current one. A replaced card is cut to a pointer so only one has buttons.

    Raises whatever the sender raises when a new card can't be posted; the caller
    rolls back so the next poll tries again. The caller commits.
    """
    card = build_card(session, conv, now, replies)
    old = conv.card_message_id
    if old is not None and not fresh:
        try:
            notifier.edit_message_text(chat_id, old, card.text, card.markup())
            return
        except Exception as exc:  # too old to edit, or deleted: post anew
            if "not modified" in str(exc):
                return
    sent = notifier.send_message(chat_id, card.text, card.markup())
    conv.card_message_id = int(sent["message_id"]) if sent.get("message_id") else None
    session.add(conv)
    if old is not None:
        name = f"{LABEL.get(conv.platform, conv.platform)} · {conv.handle or 'unknown'}"
        with contextlib.suppress(Exception):  # a stale card is harmless
            notifier.edit_message_text(chat_id, old, f"💬 {name}: newer card below ↓", None)


def purge_text(session: Session, now: datetime) -> int:
    """Clear message text older than TEXT_DAYS (Kenya DPA 2019); rows and times stay."""
    rows = session.exec(
        select(InboxMessage).where(col(InboxMessage.at) < now - timedelta(days=TEXT_DAYS))
        .where(col(InboxMessage.text).is_not(None))
    ).all()
    for row in rows:
        row.text = None
        session.add(row)
    session.commit()
    return len(rows)


def poll_inbox(session: Session, meta: MetaClient, notifier: InboxNotifier, chat_id: int,
               now: datetime, cfg: ReplyConfig | None = None) -> list[str]:
    """One poll of both inboxes; returns short summaries (no buyer data) for the log."""
    cfg = cfg or ReplyConfig()
    since_raw = get_flag(session, SINCE_FLAG)
    if since_raw is None:
        set_flag(session, SINCE_FLAG, now.isoformat())
        session.commit()
        return ["inbox started"]
    since = as_utc(datetime.fromisoformat(since_raw))
    own, done = _own_ids(meta), []
    for platform in PLATFORMS:
        try:
            threads = meta.call("GET", f"{meta.page_id}/conversations", {
                "platform": platform, "fields": "id,updated_time",
                "limit": str(THREADS_PER_POLL)}, as_page=True).get("data") or []
        except MetaError as exc:
            log.warning("inbox_list_failed", platform=platform, error=type(exc).__name__)
            done.append(f"{platform} list failed")
            continue
        for thread in threads:
            try:
                done += _poll_thread(session, meta, notifier, chat_id, now, platform,
                                     thread, own, since, cfg)
            except Exception as exc:  # one bad thread must not stop the poll
                session.rollback()
                log.warning("inbox_thread_failed", platform=platform, error=type(exc).__name__)
                done.append(f"{platform} thread failed")
    purge_text(session, now)
    return done


def _poll_thread(session: Session, meta: MetaClient, notifier: InboxNotifier, chat_id: int,
                 now: datetime, platform: str, thread: dict[str, Any], own: set[str],
                 since: datetime, cfg: ReplyConfig) -> list[str]:
    tid, updated = thread.get("id"), thread.get("updated_time")
    if not tid or not updated or parse_time(updated) < since:
        return []
    conv = session.exec(select(Conversation).where(Conversation.platform == platform)
                        .where(Conversation.thread_id == str(tid))).first()
    seen = [as_utc(t) for t in (conv.last_inbound_at, conv.last_outbound_at) if t] if conv else []
    if seen and parse_time(updated) <= max(seen):
        return []
    body = meta.call("GET", str(tid), {
        "fields": f"messages.limit({MESSAGES_PER_THREAD}){{id,created_time,from,message,attachments}}"},
        as_page=True)
    raw = (body.get("messages") or {}).get("data") or []
    if conv is None:
        conv = Conversation(platform=platform, thread_id=str(tid))
        session.add(conv)
        session.flush()
    new_in, new_out = _store_messages(session, conv, raw, own, since)
    if not new_in and not new_out:
        session.rollback()
        return []
    texts = [m.text or "" for m in session.exec(
        select(InboxMessage).where(InboxMessage.conversation_id == conv.id)
        .where(InboxMessage.direction == "in").order_by(col(InboxMessage.at))).all()]
    conv.listing_code = detect_code(session, texts) or conv.listing_code
    if new_in:
        conv.status = "OPEN"
        suggest(session, conv, cfg)
    elif new_out:
        conv.suggestion = None  # answered in the app: the old suggestion is stale
        conv.suggestion_seq += 1
    session.add(conv)
    session.flush()
    _show(session, conv, notifier, chat_id, now, fresh=bool(new_in), replies=cfg.replies)
    session.commit()
    return [f"{platform} +{new_in} in +{new_out} out"]
