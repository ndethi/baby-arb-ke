"""Telegram handlers for the Phase 1 flow. Thin: every decision lives in pipeline.py.

- Only allow-listed admins in allow-listed chats are heard (handler filters
  for messages, an explicit check for button presses).
- Pipeline work (database, model calls, Playwright) runs in a worker thread.
- Pending questions ("what's the price?", "what should change?") are kept in
  bot_state per chat and admin, so they survive a restart.
- The bot runs `cal tick` every 5 minutes itself (and right after ⏩ Now);
  tick is idempotent, so a Hermes cron running it as well is harmless.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar, cast

import structlog
from sqlalchemy.engine import Engine
from sqlmodel import Session, select
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto, Update
from telegram.error import BadRequest, NetworkError
from telegram.ext import Application, ContextTypes

from baby_arb.marketing import inventory as inv
from baby_arb.marketing import pipeline as pl
from baby_arb.marketing import sellers
from baby_arb.marketing.bot import guide
from baby_arb.marketing.bot.auth import Access
from baby_arb.marketing.bot.cards import Album, Out, Text, step_messages
from baby_arb.marketing.bot.send import telegram_copy
from baby_arb.marketing.calendar import CONTENT_KINDS, CalendarConfig, format_week, week_view
from baby_arb.marketing.inbox import poll as inbox
from baby_arb.marketing.lookup import LookupResult
from baby_arb.marketing.publish import MetaClient
from baby_arb.marketing.recall import RecallCheck
from baby_arb.marketing.render.static import RenderError
from baby_arb.marketing.tick import Notifier, tick
from baby_arb.marketing.tiktok import TikTokClient
from baby_arb.posting.store import get_flag, set_flag
from baby_arb.posting.tables import Conversation, utcnow

logger = structlog.get_logger()

T = TypeVar("T")

ALBUM_WAIT_SECONDS = 2.0
TICK_SECONDS = 300
INBOX_SECONDS = 120
CODE = r"([PLC]-\d{4})"
_MOVE = re.compile(rf"^move\s+{CODE}\s+(.+)$", re.IGNORECASE)
_SIMPLE = re.compile(rf"^(skip|posted|test|show|collected|back)\s+{CODE}$", re.IGNORECASE)
ANSWERS = frozenset({"price", "title", "set_extra"})  # Need answers that go to pl.answer
_LABEL = re.compile(rf"^label\s+{CODE}\b", re.IGNORECASE)
_SOLD = re.compile(rf"^sold\s+{CODE}\s*(.*)$", re.IGNORECASE)
_SELLER = re.compile(rf"^(seller|fee)\s+{CODE}\s*(.*)$", re.IGNORECASE)
_SIMPLE_STEPS: dict[str, Callable[[pl.Context, str], str]] = {
    "skip": pl.skip, "posted": pl.posted, "test": pl.mark_test, "collected": inv.collected,
}


@dataclass
class BotDeps:
    """Everything the handlers need (tests pass fakes)."""

    engine: Engine
    load_cfg: Callable[[], CalendarConfig]
    assets_dir: Path
    access: Access
    ops_chat_id: int | None
    renderer: pl.Renderer
    completer: pl.Completer
    lookup: Callable[[str, str | None], LookupResult] | None = None
    recall: Callable[[str | None, str | None, str | None], RecallCheck] | None = None
    meta: MetaClient | None = None  # Phase 3 publishing (None: slot reminders)
    tiktok: TikTokClient | None = None  # TikTok inbox drafts (None: send the video)
    reels: bool = False  # make the Reel MP4 after each preview and at publish time
    notifier_factory: Callable[[], Notifier] | None = None
    tick_enabled: bool = True
    inbox: MetaClient | None = None  # Phase 5a DM polling (None: off)
    replies: bool = False  # Phase 5b: Send button and replies-to-card reach the buyer
    pickup_line: str | None = None  # the "where?" answer; None: those go to a human


def deps_of(context: ContextTypes.DEFAULT_TYPE) -> BotDeps:
    """The BotDeps stored on the application."""
    deps: BotDeps = context.application.bot_data["deps"]
    return deps


# --------------------------------------------------------------------------- state

def _await_key(chat_id: int, user_id: int) -> str:
    return f"await:{chat_id}:{user_id}"


def _set_await(deps: BotDeps, chat_id: int, user_id: int, what: str | None,
               code: str | None = None) -> None:
    with Session(deps.engine) as session:
        set_flag(session, _await_key(chat_id, user_id),
                 json.dumps({"what": what, "code": code}) if what else "")
        session.commit()


def _get_await(deps: BotDeps, chat_id: int, user_id: int) -> dict[str, Any] | None:
    with Session(deps.engine) as session:
        raw = get_flag(session, _await_key(chat_id, user_id))
    if not raw:
        return None
    data: dict[str, Any] = json.loads(raw)
    return data


# --------------------------------------------------------------------------- running

def _in_session(deps: BotDeps, actor: str, fn: Callable[[pl.Context], T]) -> T:
    with Session(deps.engine) as session:
        ctx = pl.Context(session=session, cfg=deps.load_cfg(), assets_dir=deps.assets_dir,
                         actor=actor, now=utcnow(), renderer=deps.renderer,
                         completer=deps.completer, lookup=deps.lookup,
                         recall=deps.recall)
        return fn(ctx)


async def run_flow(deps: BotDeps, actor: str, fn: Callable[[pl.Context], T]) -> T | Text:
    """Run a pipeline step in a worker thread; FlowError becomes a message."""
    try:
        return await asyncio.to_thread(_in_session, deps, actor, fn)
    except pl.FlowError as exc:
        return Text(f"⚠️ {exc}")
    except RenderError as exc:
        logger.error("render failed", error=str(exc))
        return Text(f"⚠️ Rendering failed: {exc}")


async def _send_album(context: ContextTypes.DEFAULT_TYPE, chat_id: int, album: Album) -> None:
    paths = await asyncio.to_thread(lambda: [telegram_copy(p) for p in album.paths])
    if len(paths) == 1:
        await context.bot.send_photo(chat_id, paths[0].read_bytes(), caption=album.caption)
        return
    media = [InputMediaPhoto(p.read_bytes(), caption=album.caption if i == 0 else None)
             for i, p in enumerate(paths)]
    await context.bot.send_media_group(chat_id, media)


async def send_outs(context: ContextTypes.DEFAULT_TYPE, chat_id: int, outs: list[Out]) -> None:
    """Send pipeline output to the chat the admin wrote from.

    A failed image upload never swallows the captions and buttons after it.
    """
    for out in outs:
        if isinstance(out, Album):
            try:
                await _send_album(context, chat_id, out)
            except (NetworkError, OSError) as exc:
                logger.error("album send failed", error=str(exc))
                await context.bot.send_message(
                    chat_id, "⚠️ Couldn't send the images (" + type(exc).__name__ + "). The "
                    "buttons below still work; 'show <code>' tries the images again.")
        else:
            markup = None
            if out.buttons:
                markup = InlineKeyboardMarkup(
                    [[InlineKeyboardButton(t, callback_data=d) for t, d in row]
                     for row in out.buttons]
                )
            await context.bot.send_message(chat_id, out.text, reply_markup=markup)


async def _respond(context: ContextTypes.DEFAULT_TYPE, deps: BotDeps, chat_id: int,
                   user_id: int, result: object) -> None:
    """Send a step (or text) and remember what the bot is now waiting for."""
    if isinstance(result, Text):
        await send_outs(context, chat_id, [result])
        return
    if isinstance(result, str):
        await send_outs(context, chat_id, [Text(result)])
        return
    if isinstance(result, inv.InventoryReply):
        outs: list[Out] = [Album([result.image], caption="SOLD")] if result.image else []
        await send_outs(context, chat_id, [*outs, Text(result.text, result.buttons)])
        return
    if isinstance(result, pl.Need) and result.what in ANSWERS:
        _set_await(deps, chat_id, user_id, result.what, result.code)
    elif isinstance(result, pl.Question):
        _set_await(deps, chat_id, user_id, "edit", result.code)
    else:
        _set_await(deps, chat_id, user_id, None)
    if isinstance(result, pl.Need | pl.Blocked | pl.Preview | pl.Question):
        await send_outs(context, chat_id, step_messages(result))
    if isinstance(result, pl.Preview) and deps.reels:
        # ~20 s of video work: the preview goes first, the Reel follows.
        context.application.create_task(_send_reel(context, deps, chat_id, result.code))


async def _send_reel(context: ContextTypes.DEFAULT_TYPE, deps: BotDeps, chat_id: int,
                     code: str) -> None:
    """Make the round's Reel and send it; a failure is a message, never a crash."""
    from baby_arb.marketing.render.reel import ReelError

    try:
        path = await asyncio.to_thread(_in_session, deps, "system",
                                       lambda ctx: pl.make_reel(ctx, code))
        await context.bot.send_video(chat_id, path.read_bytes(), caption=f"{code} · Reel",
                                     supports_streaming=True)
    except (pl.FlowError, ReelError, NetworkError, OSError) as exc:
        logger.error("reel failed", code=code, error=str(exc))
        await context.bot.send_message(chat_id, f"⚠️ {code}: no Reel this round ({exc}). "
                                       "The stills are fine to approve.")


# --------------------------------------------------------------------------- photos

async def on_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Collect an album (photos sharing media_group_id), then run intake once."""
    msg, user = update.effective_message, update.effective_user
    if msg is None or user is None or not msg.photo:
        return
    deps = deps_of(context)
    key = msg.media_group_id or f"single:{msg.message_id}"
    albums: dict[str, dict[str, Any]] = context.chat_data.setdefault("albums", {})  # type: ignore[union-attr]
    entry = albums.setdefault(key, {"photos": [], "caption": None, "started": False})
    entry["photos"].append((msg.message_id, msg.photo[-1].file_id))
    if msg.caption:
        entry["caption"] = msg.caption
    if entry["started"]:
        return
    entry["started"] = True
    # Updates are handled one at a time, so wait for the rest of the album in a task.
    context.application.create_task(
        _finish_album(context, deps, msg.chat_id, user.id, key), update=update
    )


async def _finish_album(context: ContextTypes.DEFAULT_TYPE, deps: BotDeps, chat_id: int,
                        user_id: int, key: str) -> None:
    await asyncio.sleep(ALBUM_WAIT_SECONDS)
    albums: dict[str, dict[str, Any]] = context.chat_data.setdefault("albums", {})  # type: ignore[union-attr]
    entry = albums.pop(key, None)
    if entry is None:
        return
    photos = []
    for _mid, file_id in sorted(entry["photos"]):
        tg_file = await context.bot.get_file(file_id)
        photos.append(bytes(await tg_file.download_as_bytearray()))

    caption: str = (entry["caption"] or "").strip()
    if m := _LABEL.match(caption):  # a label photo for a listing in preview
        code = m.group(1).upper()
        await context.bot.send_message(chat_id, f"Reading the label for {code}…")
        result: object = await run_flow(deps, str(user_id),
                                        lambda ctx: pl.label(ctx, code, photos))
        await _respond(context, deps, chat_id, user_id, result)
        return
    content_kind: str | None = None
    post = re.match(r"^/post(?:@\w+)?\s+(\w+)\s*(.*)$", caption, re.IGNORECASE | re.DOTALL)
    if post:
        content_kind, caption = post.group(1).lower(), post.group(2)
    else:
        pending = _get_await(deps, chat_id, user_id)
        if pending and pending.get("what") == "post":
            content_kind = pending.get("code")
    if content_kind is not None and content_kind not in CONTENT_KINDS:
        await send_outs(context, chat_id, [Text(f"⚠️ /post needs one of: "
                                                f"{', '.join(CONTENT_KINDS)}.")])
        return
    await context.bot.send_message(chat_id, f"Got {len(photos)} photo(s). Working on it…")
    result = await run_flow(deps, str(user_id),
                            lambda ctx: pl.intake(ctx, photos, caption, content_kind))
    await _respond(context, deps, chat_id, user_id, result)


# --------------------------------------------------------------------------- text

def _replied_code(msg: Any) -> str | None:
    """The listing code in the bot message `msg` replies to, else None."""
    target = getattr(msg, "reply_to_message", None)
    if target is None or not getattr(getattr(target, "from_user", None), "is_bot", False):
        return None
    m = re.search(CODE, (target.text or "") + " " + (target.caption or ""), re.IGNORECASE)
    return m.group(1).upper() if m else None


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Text commands (move/skip/posted) and answers to pending questions."""
    msg, user = update.effective_message, update.effective_user
    if msg is None or user is None or not msg.text:
        return
    deps = deps_of(context)
    text = msg.text.strip()
    actor, chat_id = str(user.id), msg.chat_id

    if m := _MOVE.match(text):
        code, when = m.group(1).upper(), m.group(2)
        result: object = await run_flow(deps, actor, lambda ctx: pl.move(ctx, code, when))
        await _respond(context, deps, chat_id, user.id, result)
        return
    if m := _SELLER.match(text):
        verb, code, args = m.group(1).lower(), m.group(2).upper(), m.group(3)
        step = sellers.seller_command if verb == "seller" else sellers.fee_command
        result = await run_flow(deps, actor, lambda ctx: step(ctx, code, args))
        await _respond(context, deps, chat_id, user.id, result)
        return
    if m := _SOLD.match(text):
        code, args = m.group(1).upper(), m.group(2)
        result = await run_flow(deps, actor, lambda ctx: inv.sold(ctx, code, args))
        await _respond(context, deps, chat_id, user.id, result)
        return
    if m := _SIMPLE.match(text):
        verb, code = m.group(1).lower(), m.group(2).upper()
        if verb == "show":
            result = await run_flow(deps, actor, lambda ctx: pl.show(ctx, code))
        elif verb == "back":
            result = await run_flow(deps, actor, lambda ctx: inv.back(ctx, code, deps.meta))
        else:
            fn = _SIMPLE_STEPS[verb]
            result = await run_flow(deps, actor, lambda ctx: fn(ctx, code))
        await _respond(context, deps, chat_id, user.id, result)
        return

    pending = _get_await(deps, chat_id, user.id)
    if not pending or not pending.get("what"):
        # A reply to a DM thread card is an answer to that buyer (step 5b). Checked
        # before listing edits: the card mentions the listing code too.
        if (conv_id := _replied_thread(deps, msg)) is not None:
            note = await _inbox_send(deps, conv_id, text, actor, None)
            await _refresh_card(context, deps, chat_id, conv_id)
            await context.bot.send_message(chat_id, note)
            return
        # A reply to one of the bot's messages about a listing (its preview, a card)
        # is an edit of that listing: "christmas look", "price bigger"...
        if (code := _replied_code(msg)) is not None:
            await context.bot.send_message(chat_id, f"Editing {code}…")
            result = await run_flow(deps, actor, lambda ctx: pl.edit(ctx, code, text))
            await _respond(context, deps, chat_id, user.id, result)
        return
    what, code = pending["what"], pending.get("code") or ""
    if what in ANSWERS:
        result = await run_flow(deps, actor, lambda ctx: pl.answer(ctx, code, what, text))
    elif what == "edit":
        await context.bot.send_message(chat_id, f"Editing {code}…")
        result = await run_flow(deps, actor, lambda ctx: pl.edit(ctx, code, text))
    elif what == "reject":
        _set_await(deps, chat_id, user.id, None)
        result = await run_flow(deps, actor, lambda ctx: pl.reject(ctx, code, text))
    elif what == "move":
        _set_await(deps, chat_id, user.id, None)
        result = await run_flow(deps, actor, lambda ctx: pl.move(ctx, code, text))
    else:
        return
    if isinstance(result, Text) and what in {*ANSWERS, "edit"}:
        await send_outs(context, chat_id, [result])  # keep waiting for a usable answer
        return
    await _respond(context, deps, chat_id, user.id, result)


# --------------------------------------------------------------------------- buttons

async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Preview, review and reminder buttons. Ignores anyone not allow-listed."""
    query = update.callback_query
    if query is None or query.message is None or query.data is None:
        return
    deps = deps_of(context)
    chat_id = query.message.chat.id
    if not deps.access.allows(query.from_user.id, chat_id):
        await query.answer()
        return
    await query.answer()
    parts = query.data.split(":", 2)
    if len(parts) != 3 or parts[0] != "a":
        return
    action, code = parts[1], parts[2]
    actor, uid = str(query.from_user.id), query.from_user.id
    result: object
    if action == "approve":
        result = await run_flow(deps, actor, lambda ctx: pl.approve(ctx, code, checked=True))
    elif action in ("now", "nowc"):
        checked = action == "nowc"  # "⏩ Now (checked)" on a preview with an open review
        result = await run_flow(deps, actor,
                                lambda ctx: pl.approve(ctx, code, now=True, checked=checked))
        await _respond(context, deps, chat_id, uid, result)
        await run_tick(deps)
        return
    elif action == "edit":
        _set_await(deps, chat_id, uid, "edit", code)
        result = Text(f"{code}: what should change? e.g. \"price bigger, drop 'washed', "
                      "use photo 3 as main\"")
    elif action == "reject":
        _set_await(deps, chat_id, uid, "reject", code)
        result = Text(f"{code}: reason for rejecting (one line, optional)?",
                      [[("No reason", f"a:rejectx:{code}")]])
    elif action == "rejectx":
        _set_await(deps, chat_id, uid, None)
        result = await run_flow(deps, actor, lambda ctx: pl.reject(ctx, code, None))
    elif action == "move":
        _set_await(deps, chat_id, uid, "move", code)
        result = Text(f"{code}: when? e.g. 'fri 19:00', 'tomorrow 12:30', '2026-12-01 19:00'")
    elif action in ("skip", "skipc"):
        checked = action == "skipc"
        result = await run_flow(deps, actor, lambda ctx: pl.skip(ctx, code, checked=checked))
    elif action == "override":
        result = await run_flow(deps, actor, lambda ctx: pl.override(ctx, code))
    elif action == "posted":
        result = await run_flow(deps, actor, lambda ctx: pl.posted(ctx, code))
    elif action == "useref":
        result = await run_flow(deps, actor, lambda ctx: pl.use_price_ref(ctx, code))
    elif action == "reslot":
        result = await run_flow(deps, actor, lambda ctx: pl.reslot(ctx, code))
    elif action == "sold":
        result = await run_flow(deps, actor, lambda ctx: inv.sold(ctx, code))
    elif action == "soldfb":
        result = await run_flow(deps, actor,
                                lambda ctx: inv.mark_facebook_sold(ctx, deps.meta, code))
    elif action == "collected":
        result = await run_flow(deps, actor, lambda ctx: inv.collected(ctx, code))
    elif action == "back":
        result = await run_flow(deps, actor, lambda ctx: inv.back(ctx, code, deps.meta))
    elif action in ("idone", "iopen") and code.isdigit():
        await _inbox_status(query, deps, int(code), "DONE" if action == "idone" else "OPEN")
        return
    elif action == "isend" and (m := re.fullmatch(r"(\d+)-(\d+)", code)):
        conv_id, seq = int(m.group(1)), int(m.group(2))
        note = await _inbox_send(deps, conv_id, None, actor, seq)
        await _refresh_card(context, deps, chat_id, conv_id)
        await context.bot.send_message(chat_id, note)
        return
    else:
        return
    await _respond(context, deps, chat_id, uid, result)


async def _inbox_send(deps: BotDeps, conv_id: int, text: str | None, actor: str,
                      seq: int | None) -> str:
    """Send the card's suggestion (`text` None, from 📤 Send) or the admin's own text."""
    from baby_arb.marketing.inbox.send import send_reply

    def go() -> str:
        with Session(deps.engine) as session:
            conv = session.get(Conversation, conv_id)
            # An empty body still goes through send_reply, so a stale tap gets its
            # "already sent" note (seq is checked before the text).
            body = text if text is not None else ((conv.suggestion if conv else None) or "")
            return send_reply(session, deps.inbox, conv_id, body, actor, utcnow(),
                              enabled=deps.replies, expected_seq=seq).note

    return await asyncio.to_thread(go)


async def _refresh_card(context: ContextTypes.DEFAULT_TYPE, deps: BotDeps, chat_id: int,
                        conv_id: int) -> None:
    """Redraw a thread card in place after a send (it shows the reply, no Send button)."""

    def build() -> tuple[int | None, inbox.Card | None]:
        with Session(deps.engine) as session:
            conv = session.get(Conversation, conv_id)
            if conv is None:
                return None, None
            return conv.card_message_id, inbox.build_card(session, conv, utcnow(), deps.replies)

    card_id, card = await asyncio.to_thread(build)
    if card_id is None or card is None:
        return
    markup = InlineKeyboardMarkup([[InlineKeyboardButton(t, callback_data=d) for t, d in row]
                                   for row in card.buttons])
    with contextlib.suppress(BadRequest):
        await context.bot.edit_message_text(card.text, chat_id=chat_id, message_id=card_id,
                                            reply_markup=markup)


def _replied_thread(deps: BotDeps, msg: Any) -> int | None:
    """The DM thread whose ops card `msg` replies to, else None."""
    target = getattr(msg, "reply_to_message", None)
    if target is None or not getattr(getattr(target, "from_user", None), "is_bot", False):
        return None
    card_id = getattr(target, "message_id", None)
    if card_id is None:
        return None
    with Session(deps.engine) as session:
        conv = session.exec(select(Conversation)
                            .where(Conversation.card_message_id == card_id)).first()
        return conv.id if conv else None


async def _inbox_status(query: Any, deps: BotDeps, conv_id: int, status: str) -> None:
    """✅ Done / ↩️ Reopen on a DM thread card: update the status and the card in place."""

    def build() -> inbox.Card | None:
        with Session(deps.engine) as session:
            return inbox.set_status(session, conv_id, status, utcnow(), deps.replies)

    card = await asyncio.to_thread(build)
    if card is None:
        return
    markup = InlineKeyboardMarkup([[InlineKeyboardButton(t, callback_data=d) for t, d in row]
                                   for row in card.buttons])
    with contextlib.suppress(BadRequest):  # unchanged (tapped twice)
        await query.edit_message_text(card.text, reply_markup=markup)


# --------------------------------------------------------------------------- commands

def _markup(text: Text) -> InlineKeyboardMarkup | None:
    if not text.buttons:
        return None
    return InlineKeyboardMarkup([[InlineKeyboardButton(t, callback_data=d) for t, d in row]
                                 for row in text.buttons])


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/help: the guide's menu; /help <word> jumps to that page (e.g. /help sold)."""
    msg = update.effective_message
    if msg is None:
        return
    word = " ".join(context.args or [])
    if word.lower() in {"todo", "next", "waiting"}:
        deps = deps_of(context)

        def build() -> Text:
            with Session(deps.engine) as session:
                return guide.todo(session, utcnow())

        out = await asyncio.to_thread(build)
    else:
        key = guide.find_page(word) if word else None
        out = guide.page(key) if key else guide.menu()
        if word and key is None:
            out = Text(f"No help page for '{word}'. Pick a topic:", out.buttons)
    await msg.reply_text(out.text, reply_markup=_markup(out))


async def on_help_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Help buttons (h:<page>): show the page in place of the last one. Admins only."""
    query = update.callback_query
    if query is None or query.message is None or query.data is None:
        return
    deps = deps_of(context)
    await query.answer()
    if not deps.access.allows(query.from_user.id, query.message.chat.id):
        return
    data = query.data

    def build() -> Text | None:
        with Session(deps.engine) as session:
            return guide.answer(session, utcnow(), data)

    out = await asyncio.to_thread(build)
    if out is None:
        return
    try:
        await query.edit_message_text(out.text, reply_markup=_markup(out))
    except BadRequest:  # same page tapped twice, or the message is too old to edit
        await context.bot.send_message(query.message.chat.id, out.text, reply_markup=_markup(out))


async def week_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/week: this week's slots (filled, empty, capacity)."""
    if update.effective_message is None:
        return
    deps = deps_of(context)

    def build() -> str:
        cfg = deps.load_cfg()
        with Session(deps.engine) as session:
            return format_week(week_view(session, cfg, utcnow().astimezone(cfg.tz).date()))

    await update.effective_message.reply_text(await asyncio.to_thread(build))


async def slots_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/slots: the calendar rhythm (edited only in config/calendar.yaml)."""
    if update.effective_message is None:
        return
    cfg = deps_of(context).load_cfg()
    lines = ["Calendar (config/calendar.yaml):"]
    for kind, spec in cfg.slots.items():
        lines.append(f"• {kind}: {', '.join(spec.days)} {spec.time}, max {spec.max}")
    lines.append(f"Blackout: {', '.join(cfg.blackout_days) or 'none'} · min gap "
                 f"{cfg.min_gap_minutes} min")
    for s in cfg.specials:
        lines.append(f"• special {s.date:%a %d %b} {s.kind} {s.time}"
                     + (f": {s.label}" if s.label else ""))
    await update.effective_message.reply_text("\n".join(lines))


async def post_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/post teaser|tip|behind: the next album becomes a content post."""
    msg, user = update.effective_message, update.effective_user
    if msg is None or user is None:
        return
    kind = (context.args or [""])[0].lower()
    if kind not in CONTENT_KINDS:
        await msg.reply_text(f"Use /post {'|'.join(CONTENT_KINDS)}, then send the album.")
        return
    _set_await(deps_of(context), msg.chat_id, user.id, "post", kind)
    await msg.reply_text(f"OK: send the {kind} photos as one album with a one-line caption.")


async def cancel_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/cancel: forget the pending question."""
    msg, user = update.effective_message, update.effective_user
    if msg is None or user is None:
        return
    _set_await(deps_of(context), msg.chat_id, user.id, None)
    await msg.reply_text("Cancelled.")


async def stock_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/stock: live listings with days since posting, and sold awaiting collection."""
    if update.effective_message is None:
        return
    deps = deps_of(context)

    def build() -> str:
        with Session(deps.engine) as session:
            return inv.stock(session, utcnow())

    await update.effective_message.reply_text(await asyncio.to_thread(build))


async def inbox_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/inbox: open buyer DM threads, longest waiting first. /inbox forget <#> deletes
    one buyer's name and message text (a privacy request)."""
    if update.effective_message is None:
        return
    deps = deps_of(context)
    args = [a.lstrip("#") for a in (context.args or [])]

    def build() -> str:
        with Session(deps.engine) as session:
            if args and args[0].lower() == "forget":
                if len(args) != 2 or not args[1].isdigit():
                    return "Usage: /inbox forget <thread #>, e.g. /inbox forget 12"
                return inbox.forget(session, int(args[1]))
            return inbox.open_threads(session, utcnow())

    text = await asyncio.to_thread(build)
    if deps.inbox is None:
        text += "\n(The DM bridge is off: INBOX_ENABLED=false.)"
    await update.effective_message.reply_text(text)


async def pause_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/pause and /resume: stop or start scheduled messages."""
    msg = update.effective_message
    if msg is None or msg.text is None:
        return
    paused = msg.text.lstrip("/").lower().startswith("pause")
    with Session(deps_of(context).engine) as session:
        set_flag(session, "paused", "1" if paused else "0")
        session.commit()
    await msg.reply_text("⏸ Scheduled messages paused. /resume to restart." if paused
                         else "▶️ Scheduled messages resumed.")


# --------------------------------------------------------------------------- tick

def _tick_once(deps: BotDeps) -> list[str]:
    if deps.ops_chat_id is None or deps.notifier_factory is None:
        return []
    cfg = deps.load_cfg()
    with Session(deps.engine) as session:
        return tick(session, cfg, deps.notifier_factory(), deps.ops_chat_id, utcnow(),
                    meta=deps.meta, assets_dir=deps.assets_dir, reels=deps.reels,
                    tiktok=deps.tiktok)


async def run_tick(deps: BotDeps) -> list[str]:
    """One calendar tick in a worker thread; errors are logged, never raised."""
    try:
        return await asyncio.to_thread(_tick_once, deps)
    except Exception as exc:  # a failed tick must not stop the bot
        logger.error("tick failed", error=str(exc))
        return []


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Log handler errors in one line instead of a bare traceback."""
    logger.error("handler error", error=repr(context.error)[:300])


async def tick_loop(app: Application) -> None:  # type: ignore[type-arg]
    """Run cal tick every 5 minutes while the bot is up."""
    deps: BotDeps = app.bot_data["deps"]
    while True:
        done = await run_tick(deps)
        if done:
            logger.info("tick", done=done)
        await asyncio.sleep(TICK_SECONDS)


def _inbox_once(deps: BotDeps) -> list[str]:
    if deps.inbox is None or deps.notifier_factory is None or deps.ops_chat_id is None:
        return []
    with Session(deps.engine) as session:
        # OpsSender is both a Notifier and an InboxNotifier (it can edit cards).
        notifier = cast(inbox.InboxNotifier, deps.notifier_factory())
        cfg = inbox.ReplyConfig(completer=deps.completer, pickup_line=deps.pickup_line,
                                replies=deps.replies)
        return inbox.poll_inbox(session, deps.inbox, notifier, deps.ops_chat_id, utcnow(), cfg)


async def run_inbox(deps: BotDeps) -> list[str]:
    """One inbox poll in a worker thread; errors are logged (type only), never raised."""
    try:
        return await asyncio.to_thread(_inbox_once, deps)
    except Exception as exc:  # a failed poll must not stop the bot
        logger.error("inbox poll failed", error=type(exc).__name__)
        return []


async def inbox_loop(app: Application) -> None:  # type: ignore[type-arg]
    """Poll buyer DMs every 2 minutes while the bot is up (Phase 5a, read-only)."""
    deps: BotDeps = app.bot_data["deps"]
    while True:
        done = await run_inbox(deps)
        if done:
            logger.info("inbox", done=done)
        await asyncio.sleep(INBOX_SECONDS)
