# Prompt log: task/mkt-phase5b

## 2026-12-07 · Claude Code (claude-opus-5-5) · Phase 5b: tiers and one-tap sending
**Prompt** (verbatim):
> start 5b without the pickup line for now

**Decisions:**
- Tiers (`marketing/inbox/tiers.py`), table-driven with English, Swahili and Sheng phrasings. T2 is checked first: haggling or a problem always goes to a human. T0 ready answers cover "still available?", "how much?" and sold items (pointing to up to 3 other live items). "Where?" is T2 until `PICKUP_LINE` is set (Decision 2 still open). A question with no item code gets a T0 asking which item. Anything else about a listing is T1.
- T1 drafts (`marketing/inbox/drafts.py`) go through `marketing/llm.py` under the daily cap, from listing facts only. A draft naming any amount other than the listing price is dropped (the admin's price is never changed); a degraded model call leaves the card without a draft.
- Sending (`marketing/inbox/send.py`): only on an admin action, 📤 Send on the card or a reply to the card with the admin's own text (this is the plan's [Edit]: no separate edit state). Refused when `INBOX_REPLIES_ENABLED` is off, outside 24 hours of the buyer's last message, over 1000 characters, or when the card's `suggestion_seq` is stale, so a double tap or an old card sends nothing. Sent text is stored as an outbound message with the admin's id.
- Migration 0009 adds `buyer_id`, `tier`, `suggestion`, `suggestion_seq` to `conversations`. The buyer id comes from the inbound sender; nothing from DMs is logged.
- Send API is `POST /{page_id}/messages` with `messaging_type=RESPONSE` and the page token. Mocked with respx; not yet verified live for Instagram (needs a role-holder test once enabled).

**Outcome:** 5b on this branch, off by default. Not approved for merge yet.
