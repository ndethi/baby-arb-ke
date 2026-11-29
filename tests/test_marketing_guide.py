"""/help as an interactive guide: menu, pages, /help <word>, buttons, and the to-do list."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from baby_arb.marketing.bot import guide
from baby_arb.marketing.bot import handlers as h
from baby_arb.posting.tables import Listing, ScheduleRow
from sqlmodel import Session

from tests.test_marketing_bot_flow import ADMIN, OPS, STRANGER, _context, _msg, deps  # noqa: F401

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)


def _callbacks(text):
    return [d for row in text.buttons for _, d in row]


def test_menu_reaches_every_page_and_the_todo_list():
    data = _callbacks(guide.menu())
    assert data[0] == "h:todo"
    assert {d[2:] for d in data[1:]} == set(guide.PAGES)
    assert all(len(d.encode()) <= 64 for d in data)  # Telegram's callback limit


@pytest.mark.parametrize("key", list(guide.PAGES))
def test_every_page_links_to_real_pages_and_back(key):
    text = guide.page(key)
    assert text.text.startswith(guide.PAGES[key].title)
    data = _callbacks(text)
    assert "h:menu" in data and "h:todo" in data
    for d in data:
        assert d[2:] in {"menu", "todo", *guide.PAGES}
    assert len(text.text) < 4096  # one Telegram message


@pytest.mark.parametrize(("word", "key"), [
    ("sold", "sold"), ("collected", "sold"), ("tiktok", "tiktok"), ("reel", "tiktok"),
    ("seller", "seller"), ("recall", "safety"), ("move", "schedule"), ("edit", "preview"),
    ("photos", "post"), ("/stock", "sold"), ("teaser", "content"), ("sold items", "sold"),
    ("commands", "all"), ("banana", None), ("", None),
])
def test_help_word_finds_the_page(word, key):
    assert guide.find_page(word) == key


def test_commands_in_the_guide_are_ones_the_bot_understands():
    """Every 'verb P-0007 ...' example in the pages parses as the bot's own command."""
    text = "\n".join(p.body for p in guide.PAGES.values())
    examples = re.findall(r"'((?:sold|collected|back|move|skip|posted|show|test|seller|fee) "
                          r"[PL]-\d{4}[^']*)'", text)
    assert len(examples) >= 10
    for example in examples:
        assert any(rx.match(example) for rx in (h._MOVE, h._SIMPLE, h._SOLD, h._SELLER)), example


def test_answer_routes_only_help_buttons(db_engine):
    with Session(db_engine) as s:
        assert guide.answer(s, NOW, "h:menu").text == guide.menu().text
        assert guide.answer(s, NOW, "h:sold").text == guide.page("sold").text
        assert guide.answer(s, NOW, "h:todo").text.startswith("🧭")
        assert guide.answer(s, NOW, "h:nope") is None
        assert guide.answer(s, NOW, "a:approve:P-0001") is None


def test_todo_lists_what_waits_on_the_admin(db_engine):
    with Session(db_engine) as s:
        assert "Nothing." in guide.todo(s, NOW).text
        for code, status, title in [
            ("P-0001", "INTAKE", None), ("P-0002", "PREVIEW", "Graco stroller"),
            ("P-0003", "APPROVED", None), ("P-0004", "SOLD", "Chicco chair"),
            ("P-0005", "LIVE", None), ("P-0006", "SCHEDULED", None), ("P-0007", "SCHEDULED", None),
        ]:
            s.add(Listing(code=code, kind="own", status=status, title=title,
                          is_test=code == "P-0002"))
        s.add(ScheduleRow(listing_code="P-0006", kind="drop", slot_at=NOW + timedelta(days=4),
                          channels="instagram", status="QUEUED", proposed_by="system"))
        s.add(ScheduleRow(listing_code="P-0007", kind="drop", slot_at=NOW - timedelta(days=1),
                          channels="instagram", status="MISSED", proposed_by="system"))
        s.commit()
        text = guide.todo(s, NOW).text
    assert "Needs an answer (1):\n • P-0001" in text
    assert "P-0002 🧪 Graco stroller: 'show P-0002'" in text
    assert "'move P-0003 fri 19:00'" in text
    assert "'collected P-0004'" in text and "'back P-0004'" in text
    assert "Missed slots (1):\n • P-0007" in text
    assert "Coming up: 1 booked, next P-0006 Thu 03 Dec 15:00" in text
    assert "P-0005" not in text  # live items aren't waiting on anyone


# --------------------------------------------------------------------------- handlers


async def test_help_command_menu_page_and_unknown_word(deps):  # noqa: F811
    update = _msg("/help")
    await h.help_command(update, _context(deps))
    text, kwargs = (update.effective_message.reply_text.await_args.args[0],
                    update.effective_message.reply_text.await_args.kwargs)
    assert text.startswith("babyReShop bot: what do you want to do?")
    assert kwargs["reply_markup"].inline_keyboard[0][0].callback_data == "h:todo"

    await h.help_command(update, _context(deps, ["sold"]))
    assert update.effective_message.reply_text.await_args.args[0].startswith("💰")

    await h.help_command(update, _context(deps, ["banana"]))
    assert "No help page for 'banana'" in update.effective_message.reply_text.await_args.args[0]

    await h.help_command(update, _context(deps, ["todo"]))
    assert update.effective_message.reply_text.await_args.args[0].startswith("🧭")


def _press(data, user=ADMIN, chat=OPS):
    query = SimpleNamespace(data=data, from_user=SimpleNamespace(id=user),
                            message=SimpleNamespace(chat=SimpleNamespace(id=chat)),
                            answer=AsyncMock(), edit_message_text=AsyncMock())
    return SimpleNamespace(callback_query=query, effective_message=None, effective_user=None)


async def test_help_button_shows_the_page_in_place(deps):  # noqa: F811
    update = _press("h:seller")
    await h.on_help_button(update, _context(deps))
    edited = update.callback_query.edit_message_text.await_args
    assert edited.args[0].startswith("🤝 Seller listings\n\nSelling an item for a parent")


async def test_help_button_ignores_strangers(deps):  # noqa: F811
    update = _press("h:todo", user=STRANGER)
    await h.on_help_button(update, _context(deps))
    update.callback_query.edit_message_text.assert_not_awaited()
