"""Phase 5a inbox bridge: polling (Graph mocked), cards, status, purge. Synthetic data only."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
import respx
from baby_arb.marketing.bot.auth import Access
from baby_arb.marketing.bot.send import DestinationNotAllowedError, OpsSender
from baby_arb.marketing.inbox import poll as ib
from baby_arb.marketing.publish import GRAPH, MetaClient, make_inbox
from baby_arb.posting.store import set_flag
from baby_arb.posting.tables import Conversation, InboxMessage, Listing
from sqlmodel import Session, select

PAGE, IG, OPS = "111", "222", -100
NOW = datetime(2026, 12, 4, 9, 0, tzinfo=UTC)
SINCE = NOW - timedelta(hours=1)
BUYER = {"id": "9001", "username": "test_buyer"}
SHOP_IG = {"id": IG, "username": "babyreshopke"}


def _ts(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S+0000")


class FakeOps:
    """Records cards; can be told to fail sends."""

    def __init__(self) -> None:
        self.sent: list[str] = []
        self.edits: list[tuple[int, str]] = []
        self.fail_send = False
        self.next_id = 500

    def send_message(self, chat_id, text, reply_markup=None):
        assert chat_id == OPS
        if self.fail_send:
            raise RuntimeError("telegram down")
        self.sent.append(text)
        self.next_id += 1
        return {"message_id": self.next_id}

    def edit_message_text(self, chat_id, message_id, text, reply_markup=None):
        assert chat_id == OPS
        self.edits.append((message_id, text))


@pytest.fixture
def session(db_engine):
    with Session(db_engine) as s:
        s.add(Listing(code="P-0005", kind="own", status="LIVE", title="Chicco stroller",
                      price=4500))
        set_flag(s, ib.SINCE_FLAG, SINCE.isoformat())
        s.commit()
        yield s


def _meta() -> MetaClient:
    return MetaClient("tok", PAGE, IG, "secret", client=httpx.Client(), sleep=lambda s: None)


def _graph(ig_threads=(), fb_threads=(), messages=None):
    """Mock the Page token, both conversation lists and each thread's messages."""
    respx.get(f"{GRAPH}/{PAGE}").mock(return_value=httpx.Response(
        200, json={"access_token": "pagetok", "id": PAGE}))

    def conversations(request):
        plat = request.url.params["platform"]
        return httpx.Response(200, json={"data": list(ig_threads if plat == "instagram"
                                                      else fb_threads)})

    respx.get(f"{GRAPH}/{PAGE}/conversations").mock(side_effect=conversations)
    for tid, msgs in (messages or {}).items():
        respx.get(f"{GRAPH}/{tid}").mock(return_value=httpx.Response(
            200, json={"id": tid, "messages": {"data": msgs}}))


def _msg(mid, sender, text, at, **extra):
    return {"id": mid, "from": sender, "message": text, "created_time": _ts(at), **extra}


# --------------------------------------------------------------------------- parsing

@pytest.mark.parametrize(("text", "codes"), [
    ("is P-0005 available?", ["P-0005"]),
    ("p5 iko bado?", ["P-0005"]),
    ("bei ya P 5 ni ngapi", ["P-0005"]),
    ("L-0003 and p12", ["L-0003", "P-0012"]),
    ("APP5 nope, mp3 nope", []),
    ("no code here", []),
])
def test_find_codes(text, codes):
    assert ib.find_codes(text) == codes


def test_detect_code_needs_a_real_listing(session):
    assert ib.detect_code(session, ["p9 please", "and P5?"]) == "P-0005"
    assert ib.detect_code(session, ["p9 please"]) is None


# --------------------------------------------------------------------------- polling

@respx.mock
def test_first_poll_only_sets_the_start_time(db_engine):
    with Session(db_engine) as s:
        assert ib.poll_inbox(s, _meta(), FakeOps(), OPS, NOW) == ["inbox started"]
        assert not respx.calls  # no Graph calls on the first run


@respx.mock
def test_new_dm_becomes_one_card(session):
    at = NOW - timedelta(minutes=5)
    _graph(ig_threads=[{"id": "t1", "updated_time": _ts(at)}],
           messages={"t1": [_msg("m1", BUYER, "is P-0005 available?", at)]})
    ops = FakeOps()
    done = ib.poll_inbox(session, _meta(), ops, OPS, NOW)
    assert done == ["instagram +1 in +0 out"]
    conv = session.exec(select(Conversation)).one()
    assert (conv.platform, conv.handle, conv.listing_code, conv.status) == (
        "instagram", "@test_buyer", "P-0005", "OPEN")
    assert len(ops.sent) == 1
    card = ops.sent[0]
    assert "@test_buyer" in card and "P-0005" in card and "KES 4,500" in card
    assert "is P-0005 available?" in card
    # Read-only: every Graph call was a GET.
    assert all(c.request.method == "GET" for c in respx.calls)


@respx.mock
def test_old_messages_and_unchanged_threads_are_skipped(session):
    old = SINCE - timedelta(days=1)
    _graph(fb_threads=[{"id": "t2", "updated_time": _ts(old)}],
           messages={"t2": [_msg("m0", {"id": "77", "name": "Old Buyer"}, "hi", old)]})
    ops = FakeOps()
    assert ib.poll_inbox(session, _meta(), ops, OPS, NOW) == []
    assert ops.sent == [] and session.exec(select(Conversation)).first() is None


@respx.mock
def test_second_poll_with_nothing_new_does_nothing(session):
    at = NOW - timedelta(minutes=5)
    _graph(ig_threads=[{"id": "t1", "updated_time": _ts(at)}],
           messages={"t1": [_msg("m1", BUYER, "p5?", at)]})
    ops = FakeOps()
    ib.poll_inbox(session, _meta(), ops, OPS, NOW)
    ib.poll_inbox(session, _meta(), ops, OPS, NOW + timedelta(minutes=2))
    assert len(ops.sent) == 1
    assert len(session.exec(select(InboxMessage)).all()) == 1


@respx.mock
def test_shop_reply_in_app_edits_the_card_buyer_reply_posts_a_new_one(session):
    t0 = NOW - timedelta(minutes=10)
    first = [_msg("m1", BUYER, "p5?", t0)]
    _graph(ig_threads=[{"id": "t1", "updated_time": _ts(t0)}], messages={"t1": first})
    ops = FakeOps()
    ib.poll_inbox(session, _meta(), ops, OPS, NOW)
    card_id = session.exec(select(Conversation)).one().card_message_id

    t1 = t0 + timedelta(minutes=2)
    respx.reset()
    _graph(ig_threads=[{"id": "t1", "updated_time": _ts(t1)}],
           messages={"t1": [_msg("m2", SHOP_IG, "Yes, still available", t1), *first]})
    ib.poll_inbox(session, _meta(), ops, OPS, NOW)
    assert len(ops.sent) == 1  # shop's own reply: edited in place, no new ping
    assert ops.edits[-1][0] == card_id and "🏪" in ops.edits[-1][1]

    t2 = t1 + timedelta(minutes=2)
    respx.reset()
    _graph(ig_threads=[{"id": "t1", "updated_time": _ts(t2)}],
           messages={"t1": [_msg("m3", BUYER, "bei ya mwisho?", t2)]})
    ib.poll_inbox(session, _meta(), ops, OPS, NOW)
    assert len(ops.sent) == 2  # buyer wrote again: a fresh card pings the group
    assert ops.edits[-1] == (card_id, "💬 Instagram · @test_buyer: newer card below ↓")
    assert len(session.exec(select(InboxMessage)).all()) == 3


@respx.mock
def test_telegram_failure_rolls_back_so_the_next_poll_retries(session):
    at = NOW - timedelta(minutes=5)
    _graph(ig_threads=[{"id": "t1", "updated_time": _ts(at)}],
           messages={"t1": [_msg("m1", BUYER, "p5?", at)]})
    ops = FakeOps()
    ops.fail_send = True
    assert ib.poll_inbox(session, _meta(), ops, OPS, NOW) == ["instagram thread failed"]
    assert session.exec(select(InboxMessage)).first() is None
    ops.fail_send = False
    ib.poll_inbox(session, _meta(), ops, OPS, NOW)
    assert len(ops.sent) == 1


@respx.mock
def test_graph_error_is_reported_by_type_without_buyer_data(session):
    respx.get(f"{GRAPH}/{PAGE}").mock(return_value=httpx.Response(
        200, json={"access_token": "pagetok"}))
    respx.get(f"{GRAPH}/{PAGE}/conversations").mock(return_value=httpx.Response(
        400, json={"error": {"message": "(#10) needs advanced access"}}))
    done = ib.poll_inbox(session, _meta(), FakeOps(), OPS, NOW)
    assert done == ["instagram list failed", "messenger list failed"]


# --------------------------------------------------------------------------- cards and status

def _conv(session, **kw) -> Conversation:
    conv = Conversation(platform="messenger", thread_id="t9", handle="Test Buyer",
                        last_inbound_at=NOW - timedelta(minutes=30), **kw)
    session.add(conv)
    session.commit()
    return conv


def test_done_and_reopen(session):
    conv = _conv(session)
    card = ib.set_status(session, conv.id, "DONE", NOW)
    assert "✅ done" in card.text and card.buttons == [[("↩️ Reopen", f"a:iopen:{conv.id}")]]
    card = ib.set_status(session, conv.id, "OPEN", NOW)
    assert card.buttons == [[("✅ Done", f"a:idone:{conv.id}")]]
    assert ib.set_status(session, 9999, "DONE", NOW) is None


def test_open_threads_lists_open_only(session):
    _conv(session, listing_code="P-0005")
    session.add(Conversation(platform="instagram", thread_id="t8", handle="@gone",
                             status="DONE", last_inbound_at=NOW))
    session.commit()
    text = ib.open_threads(session, NOW)
    assert "1 open DM thread:" in text and "Facebook Test Buyer · P-0005 · 30 min ago" in text
    assert "@gone" not in text


def test_purge_clears_old_text_only(session):
    conv = _conv(session)
    session.add(InboxMessage(conversation_id=conv.id, meta_mid="a", direction="in",
                             text="old", at=NOW - timedelta(days=61)))
    session.add(InboxMessage(conversation_id=conv.id, meta_mid="b", direction="in",
                             text="new", at=NOW - timedelta(days=1)))
    session.commit()
    assert ib.purge_text(session, NOW) == 1
    texts = {m.meta_mid: m.text for m in session.exec(select(InboxMessage)).all()}
    assert texts == {"a": None, "b": "new"}
    assert "(text deleted)" in ib.build_card(session, conv, NOW).text


def test_long_messages_are_cut_on_the_card(session):
    conv = _conv(session)
    session.add(InboxMessage(conversation_id=conv.id, meta_mid="x", direction="in",
                             text="a" * 1000, at=NOW))
    session.commit()
    assert "a" * ib.CARD_CHARS + "…" in ib.build_card(session, conv, NOW).text


# --------------------------------------------------------------------------- wiring

def test_make_inbox_is_off_unless_enabled_and_configured():
    base = dict(meta_system_user_token="t", meta_page_id=PAGE, meta_ig_user_id=IG,
                meta_app_secret=None)
    assert make_inbox(SimpleNamespace(inbox_enabled=False, **base)) is None
    assert make_inbox(SimpleNamespace(inbox_enabled=True, **{**base, "meta_page_id": None})) is None
    assert make_inbox(SimpleNamespace(inbox_enabled=True, **base)) is not None


def test_edit_message_refuses_chats_outside_the_allow_list():
    sender = OpsSender("tok", Access(admin_ids=frozenset({1}), chat_ids=frozenset({OPS})))
    with pytest.raises(DestinationNotAllowedError):
        sender.edit_message_text(12345, 1, "x")


def test_forget_clears_name_and_text(session):
    conv = _conv(session)
    session.add(InboxMessage(conversation_id=conv.id, meta_mid="f", direction="in",
                             text="my number is 07xx", at=NOW))
    session.commit()
    assert "deleted" in ib.forget(session, conv.id)
    session.refresh(conv)
    assert (conv.handle, conv.status) == (None, "DONE")
    assert session.exec(select(InboxMessage)).one().text is None
    assert ib.forget(session, 9999) == "No DM thread #9999."
