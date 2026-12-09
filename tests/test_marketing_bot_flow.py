"""Bot handlers driven with fake Telegram objects (no network)."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qs

import pytest
from baby_arb.marketing.bot import handlers as h
from baby_arb.marketing.bot.auth import Access
from baby_arb.marketing.bot.cards import Album, Text, step_messages
from baby_arb.marketing.pipeline import Blocked, Need, Preview
from baby_arb.posting.tables import Listing, ScheduleRow
from sqlmodel import Session, select

from tests.test_marketing_pipeline import CFG, PHOTO, fake_renderer, model

ADMIN, STRANGER, OPS = 111, 999, -1001


@pytest.fixture
def deps(db_engine, tmp_path):
    return h.BotDeps(engine=db_engine, load_cfg=lambda: CFG, assets_dir=tmp_path / "assets",
                     access=Access(frozenset({ADMIN}), frozenset({ADMIN, OPS})),
                     ops_chat_id=OPS, renderer=fake_renderer, completer=model(),
                     notifier_factory=None, tick_enabled=False)


class FakeBot:
    def __init__(self):
        self.messages: list[tuple[int, str, object]] = []
        self.albums: list[int] = []
        self.photos: list[int] = []

    async def send_message(self, chat_id, text, reply_markup=None):
        self.messages.append((chat_id, text, reply_markup))

    async def send_media_group(self, chat_id, media):
        self.albums.append(len(media))

    async def edit_message_text(self, text, chat_id=None, message_id=None, reply_markup=None):
        self.__dict__.setdefault("edits", []).append((chat_id, message_id, text, reply_markup))

    async def send_photo(self, chat_id, photo, caption=None):
        self.photos.append(chat_id)

    async def get_file(self, file_id):
        return SimpleNamespace(download_as_bytearray=AsyncMock(return_value=bytearray(PHOTO)))


def _context(deps, args=None):
    tasks: list = []
    app = SimpleNamespace(bot_data={"deps": deps},
                          create_task=lambda coro, update=None: tasks.append(coro))
    return SimpleNamespace(application=app, bot=FakeBot(), chat_data={}, args=args or [],
                           tasks=tasks)


def _msg(text=None, chat=OPS, user=ADMIN, photo=False, mgid=None, mid=1, caption=None):
    message = SimpleNamespace(
        text=text, chat_id=chat, message_id=mid, media_group_id=mgid, caption=caption,
        photo=[SimpleNamespace(file_id=f"f{mid}")] if photo else [],
        reply_text=AsyncMock(),
    )
    return SimpleNamespace(effective_message=message,
                           effective_user=SimpleNamespace(id=user), callback_query=None)


def _press(data, user=ADMIN, chat=OPS):
    query = SimpleNamespace(data=data, from_user=SimpleNamespace(id=user),
                            message=SimpleNamespace(chat=SimpleNamespace(id=chat)),
                            answer=AsyncMock())
    return SimpleNamespace(callback_query=query, effective_message=None, effective_user=None)


async def _album(ctx, n=2, caption="2000 B 0-36m washed"):
    for i in range(1, n + 1):
        await h.on_photo(_msg(photo=True, mgid="g1", mid=i, caption=caption if i == 1 else None),
                         ctx)
    assert len(ctx.tasks) == 1  # one intake per album
    await ctx.tasks.pop()


@pytest.fixture(autouse=True)
def fast_album(monkeypatch):
    monkeypatch.setattr(h, "ALBUM_WAIT_SECONDS", 0)


async def test_album_to_preview_through_buttons(deps):
    ctx = _context(deps)
    await _album(ctx, n=3)
    assert any("what is it" in m[1] for m in ctx.bot.messages)

    await h.on_text(_msg("Graco FastAction Fold stroller"), ctx)
    assert ctx.bot.albums == [3]  # REVIEW goes straight to the preview
    card = ctx.bot.messages[-1]
    # The bot uses the real clock, so only the weekday and time are fixed.
    assert card[1].startswith("P-0001 · preview round 1") and "Slot: Thu" in card[1]
    assert "19:00 (drop 1/6)" in card[1] and "Check before approving" in card[1]
    labels = [b.text for row in card[2].inline_keyboard for b in row]
    assert labels[0] == "✅ Approve (checked)"

    await h.on_button(_press("a:approve:P-0001"), ctx)
    assert "approved and queued" in ctx.bot.messages[-1][1]
    with Session(deps.engine) as s:
        assert s.get(Listing, "P-0001").status == "SCHEDULED"
        photos = sorted((deps.assets_dir / "raw" / "P-0001").iterdir())
    assert len(photos) == 3


async def test_buttons_from_strangers_are_ignored(deps):
    ctx = _context(deps)
    await _album(ctx)
    before = len(ctx.bot.messages)
    await h.on_button(_press("a:reject:P-0001", user=STRANGER), ctx)
    await h.on_button(_press("a:reject:P-0001", chat=-5555), ctx)
    assert len(ctx.bot.messages) == before
    with Session(deps.engine) as s:
        assert s.get(Listing, "P-0001").status == "INTAKE"


async def test_bad_price_answer_keeps_waiting(deps):
    ctx = _context(deps)
    await _album(ctx, caption="lovely stroller")
    assert any("what's the price" in m[1] for m in ctx.bot.messages)
    await h.on_text(_msg("cheap"), ctx)
    assert ctx.bot.messages[-1][1].startswith("⚠️ Reply with the price")
    await h.on_text(_msg("1800"), ctx)
    assert "what is it" in ctx.bot.messages[-1][1]


async def test_edit_reject_and_text_commands(deps):
    ctx = _context(deps)
    await _album(ctx)
    await h.on_text(_msg("Graco Modes stroller"), ctx)

    await h.on_button(_press("a:edit:P-0001"), ctx)
    await h.on_text(_msg("price bigger, use photo 2 as main"), ctx)
    assert "Applied: make price badge larger; set photo 2 as hero" in ctx.bot.messages[-1][1]

    await h.on_button(_press("a:approve:P-0001"), ctx)
    await h.on_text(_msg("move P-0001 fri 19:00"), ctx)
    assert "moved to Fri" in ctx.bot.messages[-1][1]
    await h.on_text(_msg("posted p-0001"), ctx)
    assert "It's live" in ctx.bot.messages[-1][1]
    with Session(deps.engine) as s:
        assert s.exec(select(ScheduleRow)).one().status == "POSTED"


async def test_reject_with_reason(deps):
    ctx = _context(deps)
    await _album(ctx)
    await h.on_button(_press("a:reject:P-0001"), ctx)
    await h.on_text(_msg("too worn"), ctx)
    assert "rejected" in ctx.bot.messages[-1][1] and "too worn" in ctx.bot.messages[-1][1]


async def test_post_command_marks_next_album_as_content(deps):
    ctx = _context(deps, args=["tip"])
    await h.post_command(_msg("/post tip"), ctx)
    await _album(ctx, n=1, caption="How we recall-check")
    with Session(deps.engine) as s:
        assert s.get(Listing, "C-0001").kind == "content"
    assert ctx.bot.albums == [3]  # feed, story, one TikTok frame


async def test_pause_resume_and_week(deps):
    ctx = _context(deps)
    update = _msg("/pause")
    await h.pause_command(update, ctx)
    assert "paused" in update.effective_message.reply_text.await_args.args[0]
    update = _msg("/week")
    await h.week_command(update, ctx)
    assert "slots" in update.effective_message.reply_text.await_args.args[0]


def test_step_messages_shapes(tmp_path):
    asset = tmp_path / "feed.png"
    asset.write_bytes(b"x")
    preview = Preview("P-0001", 2, [asset], "ig", "tt", "Slot: x", ["w"], ["i"], ["e"],
                      needs_check=True, is_test=True)
    outs = step_messages(preview)
    assert isinstance(outs[0], Album) and isinstance(outs[-1], Text)
    assert len(outs[-1].buttons) == 2
    assert outs[-1].buttons[0][0] == ("✅ Approve (checked)", "a:approve:P-0001")
    assert outs[-1].text.startswith("🧪 TEST · P-0001")
    assert step_messages(Blocked("P-0002", ["car_seat"]))[0].text.startswith("⛔ P-0002")
    assert step_messages(Need("P-0003", "price", "price?"))[0].buttons == []


def test_application_wires_phase1_handlers():
    from baby_arb.config import Settings
    from baby_arb.marketing.bot.app import build_application

    settings = Settings(telegram_bot_token="123:t", telegram_admin_ids=str(ADMIN),
                        telegram_ops_chat_id=OPS, _env_file=None)
    app = build_application(settings, tick_enabled=False)
    commands = {c for hd in app.handlers[0] for c in getattr(hd, "commands", ())}
    assert {"ping", "help", "week", "slots", "post", "cancel", "pause", "resume",
            "stock"} <= commands
    assert app.bot_data["deps"].tick_enabled is False


async def test_tick_loop_starts_and_stops_with_the_app(deps, monkeypatch):
    from baby_arb.config import Settings
    from baby_arb.marketing.bot.app import build_application

    calls: list[int] = []

    async def fake_loop(app):
        calls.append(1)
        await asyncio.sleep(3600)

    monkeypatch.setattr(h, "tick_loop", fake_loop)
    deps.tick_enabled = True
    settings = Settings(telegram_bot_token="123:t", telegram_admin_ids=str(ADMIN),
                        _env_file=None)
    app = build_application(settings, deps=deps)
    await app.post_init(app)
    await asyncio.sleep(0)
    task = app.bot_data["tick_task"]
    assert calls == [1] and not task.done()
    await app.post_shutdown(app)
    assert task.cancelled()


async def test_test_command_marks_listing(deps):
    ctx = _context(deps)
    await _album(ctx)
    await h.on_text(_msg("test P-0001"), ctx)
    assert "marked as a test" in ctx.bot.messages[-1][1]


def test_bot_run_asks_telegram_for_button_presses(monkeypatch):
    """Telegram keeps the last allowed_updates filter; the bot must reset it."""
    from baby_arb.cli import app as cli_app
    from telegram import Update
    from typer.testing import CliRunner

    seen = {}

    class FakeApp:
        def run_polling(self, **kwargs):
            seen.update(kwargs)

    monkeypatch.setattr("baby_arb.marketing.bot.app.build_application",
                        lambda *_a, **_k: FakeApp())
    result = CliRunner().invoke(cli_app, ["bot", "run", "--no-tick"])
    assert result.exit_code == 0
    assert seen["allowed_updates"] == Update.ALL_TYPES
    assert "callback_query" in seen["allowed_updates"]


async def test_failed_album_still_sends_card_and_show_resends(deps, monkeypatch):
    from telegram.error import TimedOut

    ctx = _context(deps)

    async def boom(chat_id, media):
        raise TimedOut("upload too slow")

    ctx.bot.send_media_group = boom
    await _album(ctx)
    await h.on_text(_msg("Graco Modes stroller"), ctx)
    texts = [m[1] for m in ctx.bot.messages]
    assert any(t.startswith("⚠️ Couldn't send the images (TimedOut)") for t in texts)
    assert texts[-1].startswith("P-0001 · preview round 1")  # card and buttons still sent

    sent = []

    async def ok(chat_id, media):
        sent.append(len(media))

    ctx.bot.send_media_group = ok
    await h.on_text(_msg("show P-0001"), ctx)
    assert sent == [3] and ctx.bot.messages[-1][1].startswith("P-0001 · preview round 1")
    with Session(deps.engine) as s:
        assert s.get(Listing, "P-0001").round == 1  # shown again, not re-rendered


def test_telegram_copy_is_a_smaller_jpeg(tmp_path):
    import random

    from baby_arb.marketing.bot.send import telegram_copy
    from PIL import Image

    png = tmp_path / "feed_4x5.png"
    rnd = random.Random(1)
    img = Image.new("RGB", (1080, 1350))
    img.putdata([(rnd.randrange(256), rnd.randrange(256), rnd.randrange(256))
                 for _ in range(1080 * 1350)])
    img.save(png)
    jpg = telegram_copy(png)
    assert jpg.name == "feed_4x5.tg.jpg" and Image.open(jpg).format == "JPEG"
    assert jpg.stat().st_size < png.stat().st_size
    assert telegram_copy(jpg) == jpg


async def test_sold_collected_back_and_stock_from_chat(deps):
    ctx = _context(deps)
    await _album(ctx)
    await h.on_text(_msg("Graco Modes stroller"), ctx)
    await h.on_button(_press("a:approve:P-0001"), ctx)
    await h.on_text(_msg("posted P-0001"), ctx)

    await h.on_text(_msg("sold P-0001 1800 whatsapp"), ctx)
    text, markup = ctx.bot.messages[-1][1], ctx.bot.messages[-1][2]
    assert text.startswith("💰 P-0001 sold for KES 1,800 via whatsapp")
    datas = [b.callback_data for row in markup.inline_keyboard for b in row]
    assert datas == ["a:collected:P-0001", "a:back:P-0001"]  # no Facebook post to mark
    assert ctx.bot.photos == [OPS]  # the SOLD graphic

    stock = _msg("/stock")
    await h.stock_command(stock, ctx)
    assert "Sold, awaiting collection (1)" in stock.effective_message.reply_text.call_args[0][0]

    await h.on_button(_press("a:back:P-0001"), ctx)
    assert "back on sale, live again" in ctx.bot.messages[-1][1]
    await h.on_button(_press("a:sold:P-0001"), ctx)
    assert "That's the listed price" in ctx.bot.messages[-1][1]
    await h.on_text(_msg("collected p-0001"), ctx)
    assert "Sale closed at KES 2,000" in ctx.bot.messages[-1][1]


async def test_inbox_done_button_and_command(deps):
    from baby_arb.posting.tables import Conversation, utcnow

    with Session(deps.engine) as session:
        conv = Conversation(platform="instagram", thread_id="t1", handle="@test_buyer",
                            last_inbound_at=utcnow())
        session.add(conv)
        session.commit()
        conv_id = conv.id
    ctx = _context(deps)
    listing = _msg("/inbox")
    await h.inbox_command(listing, ctx)
    reply = listing.effective_message.reply_text.call_args[0][0]
    assert "1 open DM thread" in reply and "@test_buyer" in reply
    assert "INBOX_ENABLED=false" in reply  # deps.inbox is None here

    press = _press(f"a:idone:{conv_id}")
    press.callback_query.edit_message_text = AsyncMock()
    await h.on_button(press, ctx)
    text = press.callback_query.edit_message_text.call_args[0][0]
    assert "✅ done" in text
    with Session(deps.engine) as session:
        assert session.get(Conversation, conv_id).status == "DONE"

    stranger = _press(f"a:iopen:{conv_id}", user=STRANGER)
    stranger.callback_query.edit_message_text = AsyncMock()
    await h.on_button(stranger, ctx)
    stranger.callback_query.edit_message_text.assert_not_called()
    with Session(deps.engine) as session:
        assert session.get(Conversation, conv_id).status == "DONE"


async def test_reply_to_a_preview_is_an_edit_without_tapping_edit(deps):
    ctx = _context(deps)
    await _album(ctx)
    await h.on_text(_msg("Graco Modes stroller"), ctx)
    before = len(ctx.bot.messages)

    # Plain text with nothing pending and no reply is still ignored (admins chat here).
    await h.on_text(_msg("christmas look"), ctx)
    assert len(ctx.bot.messages) == before

    # A reply to someone else's message is not an edit either.
    human = _msg("christmas look")
    human.effective_message.reply_to_message = SimpleNamespace(
        text="P-0001 looks great", caption=None, from_user=SimpleNamespace(is_bot=False))
    await h.on_text(human, ctx)
    assert len(ctx.bot.messages) == before

    reply = _msg("christmas look")
    reply.effective_message.reply_to_message = SimpleNamespace(
        text=None, caption="P-0001 · preview round 1", from_user=SimpleNamespace(is_bot=True))
    await h.on_text(reply, ctx)
    assert ctx.bot.messages[before][1] == "Editing P-0001…"
    assert any("Christmas" in m[1] for m in ctx.bot.messages[before + 1:])


def _send_thread(deps):
    from datetime import timedelta

    from baby_arb.posting.tables import Conversation, utcnow

    with Session(deps.engine) as session:
        conv = Conversation(platform="instagram", thread_id="t5", handle="@test_buyer",
                            buyer_id="9001", last_inbound_at=utcnow() - timedelta(minutes=3),
                            tier="T0", suggestion="Yes, it's available.", suggestion_seq=2,
                            card_message_id=777)
        session.add(conv)
        session.commit()
        return conv.id


def _replying(deps, replies=True):
    import dataclasses

    import httpx
    import respx
    from baby_arb.marketing.publish import GRAPH, MetaClient

    router = respx.mock(assert_all_called=False)
    router.get(f"{GRAPH}/111").mock(return_value=httpx.Response(
        200, json={"access_token": "pagetok", "id": "111"}))
    route = router.post(f"{GRAPH}/111/messages").mock(return_value=httpx.Response(
        200, json={"recipient_id": "9001", "message_id": "mid.sent"}))
    meta = MetaClient("tok", "111", "222", "secret", client=httpx.Client(),
                      sleep=lambda s: None)
    return dataclasses.replace(deps, inbox=meta, replies=replies), router, route


async def test_send_button_sends_the_suggestion_once(deps):
    conv_id = _send_thread(deps)
    deps, router, route = _replying(deps)
    ctx = _context(deps)
    with router:
        await h.on_button(_press(f"a:isend:{conv_id}-2"), ctx)
        await h.on_button(_press(f"a:isend:{conv_id}-2"), ctx)  # tapped twice
        await h.on_button(_press(f"a:isend:{conv_id}-3", user=STRANGER), ctx)
        assert route.call_count == 1  # respx resets call stats on exit
    notes = [m[1] for m in ctx.bot.messages]
    assert notes[0].startswith("📤 Sent to @test_buyer") and "already sent" in notes[1]
    assert len(notes) == 2  # the stranger gets nothing
    assert ctx.bot.edits[0][1] == 777 and "📤 Send" not in str(ctx.bot.edits[0][3])


async def test_reply_to_a_thread_card_sends_the_admins_text(deps):
    conv_id = _send_thread(deps)
    deps, router, route = _replying(deps)
    ctx = _context(deps)
    reply = _msg("Yes! KES 4,500, pickup today")
    reply.effective_message.reply_to_message = SimpleNamespace(
        message_id=777, text="💬 #1 Instagram · @test_buyer\nAbout P-0005", caption=None,
        from_user=SimpleNamespace(is_bot=True))
    with router:
        await h.on_text(reply, ctx)
        assert route.call_count == 1
        body = parse_qs(route.calls.last.request.content.decode())
    assert json.loads(body["message"][0]) == {"text": "Yes! KES 4,500, pickup today"}
    assert ctx.bot.messages[-1][1].startswith("📤 Sent")
    assert not any("Editing" in m[1] for m in ctx.bot.messages)  # not a listing edit
    from baby_arb.posting.tables import InboxMessage

    with Session(deps.engine) as session:
        row = session.exec(select(InboxMessage)).one()
        assert (row.direction, row.sent_by, row.conversation_id) == ("out", str(ADMIN), conv_id)


async def test_replies_off_sends_nothing(deps):
    conv_id = _send_thread(deps)
    deps, router, route = _replying(deps, replies=False)
    ctx = _context(deps)
    with router:
        await h.on_button(_press(f"a:isend:{conv_id}-2"), ctx)
        assert route.call_count == 0
    assert "Sending is off" in ctx.bot.messages[-1][1]
