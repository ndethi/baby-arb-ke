# Prompt log: task/mkt-phase5a

## 2026-12-04 · Claude Code (claude-opus-5-5)
**Prompt** (verbatim):
> sent a message to the page from a non-admin user

> it's in business suite inbox, draft the app review and start 5a

**Decisions:**
- Step 0 probe (counts, folders and scopes only; no message content read): 0 conversations
  on both platforms in inbox, pending, spam and page_done, with `pages_messaging` and
  `instagram_manage_messages` granted. The DM was in Business Suite, so Standard Access is
  hiding non-role users: App Review drafted in `docs/marketing/META_APP_REVIEW.md`.
- Stacked on `task/mkt-phase5-plan`; built in a separate worktree because the main working
  copy (which the shop bot runs from) was on another session's branch.
- Migration 0008 creates only `conversations` and `messages`; `funnel_events` and `contacts`
  wait for 5c when something writes them (the repo rule: a phase's migration creates the
  tables it uses).
- The 60-day text purge moved into 5a, because 5a already stores text. Added
  `/inbox forget <#>` so the privacy page can promise deletion on request.
- Privacy page gains an "Instagram and Facebook messages" section; it said "we store no
  buyer details", which would be false once 5a runs, and Meta's reviewers read it.
- Cards: a new buyer message posts a fresh card (so the group is notified) and cuts the
  old card to a pointer; a shop reply typed in Meta's app edits the card in place.
- A Telegram failure rolls the poll back so the next poll retries; nothing is lost.
- The first poll only records a start time, so switching on doesn't flood old threads.
- Separate `INBOX_ENABLED` flag and `make_inbox`, so DMs can be read with publishing off.
- Not verified live: the Graph field expansion `messages.limit(10){…}` and that the shop's
  own Instagram replies carry `from.id == META_IG_USER_ID`. Both are checked by the first
  role-holder DM after `INBOX_ENABLED=true`.

**Outcome:** schema, poller, cards, buttons, `/inbox`, guide page, tests, App Review draft,
privacy page section. Not pushed. Left: pickup line (decision 2), 5b sending.
