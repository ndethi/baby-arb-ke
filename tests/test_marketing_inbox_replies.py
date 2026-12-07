"""Phase 5b: tiers, T0 answers, T1 drafts, the Send rules and cards. Synthetic data only.

Graph is mocked with respx; no live sends.
"""

from __future__ import annotations

import json
from datetime import timedelta

import httpx
import pytest
import respx
from baby_arb.marketing.inbox import drafts, tiers
from baby_arb.marketing.inbox import poll as ib
from baby_arb.marketing.inbox.send import send_reply
from baby_arb.marketing.llm import LLMResult
from baby_arb.marketing.publish import GRAPH
from baby_arb.posting.tables import Conversation, InboxMessage, Listing
from sqlmodel import select

from tests.test_marketing_inbox import (  # noqa: F401
    BUYER,
    NOW,
    OPS,
    PAGE,
    FakeOps,
    _graph,
    _meta,
    _msg,
    _ts,
    session,
)

PICKUP = "Pickup at Yaya Centre, Mon-Sat 10:00-18:00."


@pytest.fixture
def shop(session):  # noqa: F811
    session.add(Listing(code="P-0006", kind="own", status="SOLD", title="Swing", price=13000))
    session.add(Listing(code="P-0007", kind="own", status="SCHEDULED", title="Walker",
                        price=2000))
    session.add(Listing(code="P-0008", kind="own", status="LIVE", title="Bouncer",
                        price=3000, grade="A", age_range="0-6m"))
    session.commit()
    return session


# --------------------------------------------------------------------------- tiers

@pytest.mark.parametrize(("text", "code", "tier", "has"), [
    ("is it still available?", "P-0005", "T0", "Yes, P-0005 (Chicco stroller) is still"),
    ("iko bado?", "P-0005", "T0", "still available"),
    ("bei ni ngapi?", "P-0005", "T0", "KES 4,500"),
    ("how much", "P-0005", "T0", "is KES 4,500"),
    ("available and how much?", "P-0005", "T0", "available at KES 4,500"),
    ("is P-0006 available?", "P-0006", "T0", "Sorry, P-0006 has been sold"),
    ("price?", None, "T0", "Which item do you mean?"),
    ("last price?", "P-0005", "T2", None),
    ("punguza kidogo", "P-0005", "T2", None),
    ("nitakupa 3000", "P-0005", "T2", None),
    ("can you do 4000 bob", "P-0005", "T2", None),
    ("it arrived broken, refund", "P-0005", "T2", None),
    ("mko wapi?", "P-0005", "T2", None),  # no pickup line yet
    ("hello", None, "T2", None),
    ("", "P-0005", "T2", None),
    ("is it available?", "P-0007", "T2", None),  # not posted yet
    ("does it fold flat?", "P-0005", "T1", None),
])
def test_triage(shop, text, code, tier, has):
    result = tiers.triage(shop, text, code, None)
    assert result.tier == tier
    if has:
        assert has in (result.reply or "")
    if tier != "T0":
        assert result.reply is None


def test_where_uses_the_pickup_line_once_set(shop):
    assert tiers.triage(shop, "where are you?", None, PICKUP).reply == PICKUP
    both = tiers.triage(shop, "available? where to pick up?", "P-0005", PICKUP)
    assert both.tier == "T0" and "still available" in both.reply and PICKUP in both.reply


def test_sold_reply_offers_live_items_and_never_a_discount(shop):
    reply = tiers.triage(shop, "still there?", "P-0006", None).reply or ""
    assert "P-0008 (Bouncer) at KES 3,000" in reply and "P-0005" in reply
    for word in ("discount", "%", "offer"):
        assert word not in reply.lower()


# --------------------------------------------------------------------------- drafts

def _completer(text, degraded=False):
    calls = []

    def complete(purpose, messages, **kw):
        calls.append((purpose, messages))
        return LLMResult(None if degraded else text, degraded, "down" if degraded else None)
    return complete, calls


def test_draft_uses_only_listing_facts(shop):
    complete, calls = _completer("Yes, it folds flat. Grade A, for 0-6m.")
    listing = shop.get(Listing, "P-0008")
    assert drafts.draft_reply(listing, "does it fold?", complete) == \
        "Yes, it folds flat. Grade A, for 0-6m."
    purpose, messages = calls[0]
    assert purpose == "dm_draft"
    assert "KES 3,000" in messages[1]["content"] and "does it fold?" in messages[1]["content"]
    assert "Never change the price" in messages[0]["content"]


@pytest.mark.parametrize("text", ["Sure, KES 2,500 is fine.", "I can do 2800 bob.",
                                  "ksh 100 off"])
def test_draft_naming_another_price_is_dropped(shop, text):
    complete, _ = _completer(text)
    assert drafts.draft_reply(shop.get(Listing, "P-0008"), "q", complete) is None


def test_draft_degrades_to_none(shop):
    complete, _ = _completer("", degraded=True)
    assert drafts.draft_reply(shop.get(Listing, "P-0008"), "q", complete) is None


# --------------------------------------------------------------------------- poll + card

def _poll(session, msgs, cfg, tid="t1"):  # noqa: F811
    _graph(ig_threads=[{"id": tid, "updated_time": _ts(NOW)}], messages={tid: msgs})
    ops = FakeOps()
    ib.poll_inbox(session, _meta(), ops, OPS, NOW, cfg)
    conv = session.exec(select(Conversation)).one()
    return conv, ops


@respx.mock
def test_poll_stores_buyer_and_shows_a_ready_answer_with_send(shop):
    conv, ops = _poll(shop, [_msg("m1", BUYER, "is P-0005 still available?",
                                  NOW - timedelta(minutes=5))],
                      ib.ReplyConfig(replies=True))
    assert conv.buyer_id == BUYER["id"] and conv.tier == "T0"
    assert "still available" in conv.suggestion
    card = ib.build_card(shop, conv, NOW, replies=True)
    assert "💡 Ready answer" in card.text and "or tap 📤 Send" in card.text
    assert ("📤 Send", f"a:isend:{conv.id}-{conv.suggestion_seq}") in card.buttons[0]
    assert "Ready answer" in ops.sent[0]


@respx.mock
def test_card_without_replies_has_no_send_button(shop):
    conv, _ = _poll(shop, [_msg("m1", BUYER, "P-0005 price?", NOW - timedelta(minutes=5))],
                    ib.ReplyConfig(replies=False))
    card = ib.build_card(shop, conv, NOW, replies=False)
    assert all(label != "📤 Send" for label, _ in card.buttons[0])
    assert "sending from here is off" in card.text


@respx.mock
def test_t1_drafts_through_the_completer_and_t2_has_no_suggestion(shop):
    complete, calls = _completer("It folds flat, yes.")
    conv, _ = _poll(shop, [_msg("m1", BUYER, "P-0008 does it fold?",
                                NOW - timedelta(minutes=5))],
                    ib.ReplyConfig(completer=complete, replies=True))
    assert (conv.tier, conv.suggestion) == ("T1", "It folds flat, yes.") and len(calls) == 1
    assert "✍️ Draft" in ib.build_card(shop, conv, NOW, True).text


@respx.mock
def test_haggling_needs_a_human(shop):
    conv, _ = _poll(shop, [_msg("m1", BUYER, "P-0005 last price?", NOW - timedelta(minutes=5))],
                    ib.ReplyConfig(replies=True))
    assert (conv.tier, conv.suggestion) == ("T2", None)
    card = ib.build_card(shop, conv, NOW, True)
    assert "needs you" in card.text and all(lbl != "📤 Send" for lbl, _ in card.buttons[0])


@respx.mock
def test_closed_window_hides_send(shop):
    conv, _ = _poll(shop, [_msg("m1", BUYER, "P-0005 price?", NOW - timedelta(minutes=5))],
                    ib.ReplyConfig(replies=True))
    later = NOW + timedelta(hours=25)
    card = ib.build_card(shop, conv, later, True)
    assert "window has closed" in card.text
    assert all(lbl != "📤 Send" for lbl, _ in card.buttons[0])


# --------------------------------------------------------------------------- sending

def _thread(session, **kw):  # noqa: F811
    conv = Conversation(platform="instagram", thread_id="t9", handle="@b", buyer_id="9001",
                        last_inbound_at=NOW - timedelta(hours=1), tier="T0",
                        suggestion="Yes, available.", suggestion_seq=3, **kw)
    session.add(conv)
    session.commit()
    return conv


@respx.mock
def test_send_posts_once_and_records_the_admin(shop):
    respx.get(f"{GRAPH}/{PAGE}").mock(return_value=httpx.Response(
        200, json={"access_token": "pagetok", "id": PAGE}))
    route = respx.post(f"{GRAPH}/{PAGE}/messages").mock(return_value=httpx.Response(
        200, json={"recipient_id": "9001", "message_id": "mid.out1"}))
    conv = _thread(shop)
    result = send_reply(shop, _meta(), conv.id, "Yes, available.", "42", NOW, enabled=True,
                        expected_seq=3)
    assert result.sent and route.call_count == 1
    form = dict(httpx.QueryParams(route.calls.last.request.content.decode()))
    assert json.loads(form["recipient"]) == {"id": "9001"}
    assert json.loads(form["message"]) == {"text": "Yes, available."}
    assert form["messaging_type"] == "RESPONSE" and form["access_token"] == "pagetok"
    row = shop.exec(select(InboxMessage).where(InboxMessage.direction == "out")).one()
    assert (row.meta_mid, row.sent_by) == ("mid.out1", "42")
    shop.refresh(conv)
    assert conv.suggestion is None and conv.suggestion_seq == 4
    again = send_reply(shop, _meta(), conv.id, "Yes, available.", "42", NOW, enabled=True,
                       expected_seq=3)
    assert not again.sent and route.call_count == 1  # a second tap sends nothing


@pytest.mark.parametrize(("setup", "kwargs", "why"), [
    ({}, {"enabled": False}, "Sending is off"),
    ({"buyer_id": None}, {}, "hasn't written"),
    ({"last_inbound_at": NOW - timedelta(hours=25)}, {}, "24-hour"),
    ({}, {"expected_seq": 2}, "already sent or has changed"),
    ({}, {"text": "   "}, "Nothing to send"),
    ({}, {"text": "x" * 1001}, "Too long"),
])
@respx.mock
def test_send_refuses_without_calling_meta(shop, setup, kwargs, why):
    route = respx.post(f"{GRAPH}/{PAGE}/messages").mock(return_value=httpx.Response(200))
    conv = _thread(shop)
    for k, v in setup.items():
        setattr(conv, k, v)
    shop.add(conv)
    shop.commit()
    args = {"enabled": True, "expected_seq": 3, "text": "hi", **kwargs}
    result = send_reply(shop, _meta(), conv.id, args.pop("text"), "42", NOW, **args)
    assert not result.sent and why in result.note and route.call_count == 0


@respx.mock
def test_meta_refusal_sends_nothing_and_keeps_the_suggestion(shop):
    respx.get(f"{GRAPH}/{PAGE}").mock(return_value=httpx.Response(
        200, json={"access_token": "pagetok", "id": PAGE}))
    respx.post(f"{GRAPH}/{PAGE}/messages").mock(return_value=httpx.Response(
        400, json={"error": {"message": "outside of allowed window"}}))
    conv = _thread(shop)
    result = send_reply(shop, _meta(), conv.id, "hi", "42", NOW, enabled=True)
    assert not result.sent and "Meta refused" in result.note
    shop.refresh(conv)
    assert conv.suggestion == "Yes, available." and conv.suggestion_seq == 3
    assert shop.exec(select(InboxMessage)).all() == []


@respx.mock
def test_our_sent_message_is_not_stored_twice_by_the_poller(shop):
    respx.get(f"{GRAPH}/{PAGE}").mock(return_value=httpx.Response(
        200, json={"access_token": "pagetok", "id": PAGE}))
    respx.post(f"{GRAPH}/{PAGE}/messages").mock(return_value=httpx.Response(
        200, json={"recipient_id": "9001", "message_id": "mid.out1"}))
    conv = _thread(shop, card_message_id=None)
    send_reply(shop, _meta(), conv.id, "hi", "42", NOW, enabled=True)
    shop.add(InboxMessage(conversation_id=conv.id, meta_mid="m0", direction="in", text="q",
                          at=NOW - timedelta(hours=1)))
    shop.commit()
    new_in, new_out = ib._store_messages(shop, conv, [
        _msg("mid.out1", {"id": PAGE}, "hi", NOW)], {PAGE}, NOW - timedelta(days=1))
    assert (new_in, new_out) == (0, 0)
    assert len(shop.exec(select(InboxMessage).where(InboxMessage.direction == "out")).all()) == 1

