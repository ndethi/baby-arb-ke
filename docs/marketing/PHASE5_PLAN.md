# Phase 5 plan: inbox bridge

Status: decisions 1, 3 and 4 taken (one-tap T0, polling, step 0 done 2026-12-04); 2 open.
Builds on `ENGINE_SPEC.md` Phase 5. Step 5a built on `task/mkt-phase5a` (off until
`INBOX_ENABLED=true`). Step 5b built on `task/mkt-phase5b` (sending off until
`INBOX_REPLIES_ENABLED=true`; "where?" goes to T2 until `PICKUP_LINE` is set). App Review draft: `META_APP_REVIEW.md`.

**Step 0 result (2026-12-04):** a DM from a non-role account reached the Page (seen in
Business Suite), but the API returned 0 conversations in every folder (inbox, pending,
spam, page_done) on both platforms, with all scopes present. Standard Access hides it:
App Review for Advanced Access is needed before real buyers show up. 5a is built and
tested against role-holder accounts meanwhile. The Instagram "Allow access to
messages" switch was not found in the app; it is moot until Advanced Access.

## Goal

Buyer DMs on Instagram and the Facebook Page show up in the babyReShop Ops Telegram
group as thread cards. The admin answers from Telegram in one tap. Simple questions
get a ready answer from the database, harder ones get a drafted reply, and haggling or
problems go to a human. Every DM about a listing code is counted, so the funnel
(DM → price agreed → sold → collected) fills itself.

## What we already have (checked 2026-12-03)

- The Meta system user token already holds `pages_messaging` and
  `instagram_manage_messages` (plus publishing and `ads_read`). No new permission to request.
- Reading `/{page}/conversations` works for both `messenger` and `instagram` (0
  conversations returned; see the access risk below).
- `publish.MetaClient` (Graph calls, appsecret_proof, token-free errors), `llm.py`
  (daily cap), the bot's admin allow-list, the tick loop, and `sales` for sold and collected.

## The two risks to settle first (step 0, about an hour, mostly your taps)

1. **Who the app may read and answer.** In Meta's Standard Access an app only sees
   messages from people with a role on the app. To read and reply to real buyers the
   app may need **Advanced Access** for `pages_messaging` and `instagram_manage_messages`,
   which means App Review (business verification, a screencast, like TikTok's).
   Test: a friend (no role on the app) DMs @babyreshopke and the Page; we check
   whether the conversation API returns it. If not, we start App Review on day one
   and build against role-holder test accounts meanwhile.
2. **Instagram's message access switch.** In the Instagram app: Settings → Messages
   and story replies → Message controls → Connected tools → "Allow access to messages"
   must be on, or the API sees no Instagram DMs.

## Hard rule this phase touches

`AGENTS.md`: "no buyer is messaged without an admin action". The spec's open decisions
say automatic T0 replies are on from day one. These conflict; **Decision 1** below
settles it. Until then every outgoing message is an admin tap.

## Design

### Transport: polling first, webhooks later
- A `cal tick`-style job (inside the bot's tick loop) polls both inboxes every 2 minutes
  (`/{page}/conversations?platform=…` with `updated_time`, then new messages only).
- No public endpoint, no Cloudflare tunnel, nothing to expose from the Mac, and it
  survives the Mac sleeping (it catches up on wake). 2 to 4 minutes of delay is fine
  for a shop.
- Webhooks through a Cloudflare tunnel stay a later option (step 5e) if the delay matters.

### Data (migration 0008)
| Table | Columns |
|---|---|
| `conversations` | id, platform, thread_id (Meta), handle, listing_code (nullable), tier, status (OPEN/WAITING/DONE), last_inbound_at, last_outbound_at, card_message_id |
| `messages` | conversation_id, meta_mid (unique), direction (in/out), text, tier, sent_by (auto/admin id), at |
| `funnel_events` | listing_code, platform, stage (dm/price_agreed/sold/collected), conversation_id, at |
| `contacts` | id, channel, handle, opt_in, opt_in_at, interest_stage, last_purchase_code |

Privacy (Kenya Data Protection Act 2019): no children's names or birth dates; message
text is deleted after 60 days (counts and funnel rows stay); handles in `contacts`
only with opt-in. Nothing from DMs is ever logged.

### Tiers (deterministic first, model only for drafts)
- **Code detection:** `P-0007` / `L-0003` in the text, also "p7", "P 7". If the DM
  replies to one of our posts and Meta includes the post, map it through `publications`.
- **T0 (answer from the database, fixed templates, no model text):**
  - available? / "iko bado?": LIVE or SCHEDULED → yes with price and pickup line;
    SOLD → "sold, here's what's similar" (other LIVE items of that category);
  - price? / "bei?" / "ni ngapi?": the admin's price, word for word;
  - where / pickup / delivery: the shop's pickup line (config);
  - "how do I sell my item?": the seller-listing explainer.
- **T1 (drafted by the model, admin sends):** condition, size, delivery cost, holding an
  item, seller-listing details, anything with a code that isn't T0. Drafts go through
  `llm.py` under the daily cap and may only state facts from the listing record.
- **T2 (human only, both admins pinged):** haggling ("last price", "discount", a lower
  number), payment problems, complaints, anything unclear. No draft beyond "noted".
- A seller's WhatsApp is never auto-sent; on an L-code with consent it's a T1 draft.

### Telegram
- One thread card per conversation in the ops group, edited in place as messages arrive:
  platform, handle, the last messages, detected code, tier, suggested reply, and buttons
  **[Send] [Edit] [I'll answer in app] [Price agreed]**.
- Edit: reply to the card with the new text; the bot sends that.
- `/inbox` lists open threads; quiet hours 22:00 to 07:00 hold T1/T2 pings till morning.
- The 24-hour window is enforced: outside it the Send button is replaced with
  "Reply in the app (window closed)".
- Price agreed → `funnel_events`; the existing `sold` / `collected` close it.
- After `collected`, the card offers "Ask about the next drop?" → a yes is stored in
  `contacts` with the date (Phase 6 uses it).

### Sending
- A new `marketing/inbox/send.py`, separate from `OpsSender`: Send API for Messenger and
  Instagram, only to a thread that wrote to us, only inside 24 hours, one message per
  tap, and every send recorded in `messages` with the admin's id.

### Funnel readout
- The 18:30 `daily_tomorrow` digest gains one line: DMs today, by code, and price-agreed
  count. Phase 4 (ads) will join it later.

## Build steps (each its own PR, gate + tests)

| Step | What you get | Sends to buyers? |
|---|---|---|
| 5a | Schema (`conversations`, `messages`; funnel and contacts tables wait for 5c), inbox poller, thread cards in Telegram, ✅ Done / ↩️ Reopen, `/inbox`, `/inbox forget <#>`, 60-day text purge (moved up from 5c because 5a already stores text). Read-only. | No |
| 5b | Tiers, T0 templates and T1 drafts shown on the card; **📤 Send** sends the suggestion on your tap, or reply to the card to send your own words (that is the Edit); 24-hour window; a stale or second tap sends nothing. Built. | Only on your tap |
| 5c | Funnel events, Price agreed, digest line, quiet hours, opt-in contacts, 60-day text purge. | Only on your tap |
| 5d | *(only if Decision 1 = auto)* T0 sends automatically, `/pause` stops it, admins see a copy. | Yes, T0 only |
| 5e | *(optional)* Webhooks through a Cloudflare tunnel for instant delivery. | — |

Tests mock Graph with respx; tier rules are table-driven with English, Swahili and Sheng
phrasings; no live sends in tests. Done (spec): a test DM gets a T0 answer, a T1 draft is
sent with one tap, and funnel counts appear in the daily readout.

## Decisions for Watson

1. ~~T0 replies~~ **Decided: one tap.** The hard rule stands; step 5d (automatic T0)
   is revisited after about two weeks of suggestions.
2. **Pickup line:** the exact text buyers get for "where?" (area, landmark, days/times,
   delivery option and who pays).
3. ~~Transport~~ **Decided: polling every 2 minutes.** Webhooks stay optional (5e).
4. ~~Step 0 test~~ **Done 2026-12-04:** Standard Access hides non-role DMs; App Review
   needed (`META_APP_REVIEW.md`).
