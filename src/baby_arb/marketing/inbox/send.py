"""Send one reply to a buyer, always on an admin's tap (Phase 5b).

The AGENTS.md rule "no buyer is messaged without an admin action" is enforced here:
this is the only code that posts to Meta's Send API, and it is only reached from the
ops group's Send button or a reply to a thread card, by an allow-listed admin.

Every send must pass, in order: replies switched on (INBOX_REPLIES_ENABLED), the
thread exists, the buyer wrote first (we have their id and an inbound time), the
24-hour window is open, the text is non-empty and not too long, and (for the Send
button) the suggestion is still the one on the card. One message per call; each is
stored in `messages` with the admin's id. Buyer text is never logged.

Both platforms use the Page's Send API with the Page token (Messenger Platform, and
Instagram messaging through the linked Page): POST /{page-id}/messages.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta

import structlog
from sqlmodel import Session

from baby_arb.marketing.publish import MetaClient, MetaError
from baby_arb.posting.tables import Conversation, InboxMessage, as_utc

log = structlog.get_logger(__name__)

WINDOW = timedelta(hours=24)
MAX_CHARS = 1000


@dataclass(frozen=True)
class SendResult:
    """Whether a reply went out, and what to tell the admin."""

    sent: bool
    note: str


def window_open(conv: Conversation, now: datetime) -> bool:
    """True while the buyer's last message is under 24 hours old."""
    return conv.last_inbound_at is not None and now - as_utc(conv.last_inbound_at) < WINDOW


def send_reply(session: Session, meta: MetaClient | None, conv_id: int, text: str,
               admin_id: str, now: datetime, *, enabled: bool,
               expected_seq: int | None = None) -> SendResult:
    """Send `text` to the buyer of thread `conv_id` if every rule allows it.

    `expected_seq` comes from the Send button: when the suggestion has changed or
    was already sent, nothing is sent. Commits on success.
    """
    if not enabled or meta is None:
        return SendResult(False, "Sending is off (INBOX_REPLIES_ENABLED=false). "
                                 "Reply in the Instagram or Facebook app.")
    conv = session.get(Conversation, conv_id)
    if conv is None:
        return SendResult(False, f"No DM thread #{conv_id}.")
    if expected_seq is not None and expected_seq != conv.suggestion_seq:
        return SendResult(False, f"#{conv_id}: that suggestion was already sent or has "
                                 "changed; nothing sent. Check the latest card.")
    if not conv.buyer_id or conv.last_inbound_at is None:
        return SendResult(False, f"#{conv_id}: the buyer hasn't written to us here, "
                                 "so we can't message them.")
    if not window_open(conv, now):
        return SendResult(False, f"#{conv_id}: the 24-hour reply window has closed. "
                                 "Reply in the app.")
    body = text.strip()
    if not body:
        return SendResult(False, "Nothing to send.")
    if len(body) > MAX_CHARS:
        return SendResult(False, f"Too long ({len(body)} characters, max {MAX_CHARS}).")
    try:
        resp = meta.call("POST", f"{meta.page_id}/messages", {
            "recipient": json.dumps({"id": conv.buyer_id}),
            "message": json.dumps({"text": body}),
            "messaging_type": "RESPONSE",
        }, as_page=True)
    except MetaError as exc:
        log.warning("inbox_send_failed", conv=conv_id, error=type(exc).__name__)
        return SendResult(False, f"#{conv_id}: Meta refused the message ({exc}). "
                                 "Nothing was sent; reply in the app.")
    mid = str(resp.get("message_id") or f"local-{conv_id}-{now.timestamp():.0f}")
    session.add(InboxMessage(conversation_id=conv_id, meta_mid=mid, direction="out",
                             text=body, sent_by=admin_id, at=now))
    conv.last_outbound_at = now
    conv.suggestion = None
    conv.suggestion_seq += 1
    session.add(conv)
    session.commit()
    log.info("inbox_sent", conv=conv_id, platform=conv.platform)
    return SendResult(True, f"📤 Sent to {conv.handle or 'the buyer'} (#{conv_id}).")
