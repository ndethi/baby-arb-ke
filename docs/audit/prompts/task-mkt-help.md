# Prompt log: task/mkt-help

## 2026-11-29 · Claude Code (claude-opus-5-5) · interactive /help guide
**Prompt** (verbatim):
> yes use babyReShop KE, go ahead, confirm there wont be conflict with the main page being named the same, another PR to think about is we need a slash help command in the bot that helps an admin understand what they need to do to post, save sold, etc consider a sort of an interactive help guide

**Decisions:**
- /help opens a topic menu with inline buttons (callback `h:<page>`, its own handler, admins only); pages are short step-by-step guides with buttons to related pages and back. Tapping edits the message in place (falls back to a new message when Telegram refuses the edit).
- `/help <word>` jumps to a page (`/help sold`, `/help tiktok`); unknown words show the menu.
- "What's waiting on me?" (button or `/help todo`) reads live listings and lists, per item, the command to run next: questions to answer, previews to approve, approved items with no slot, sold items not collected, missed slots, and the next booked post. Read-only: it never changes anything.
- The old one-screen cheatsheet stays as the "All commands" page.
- Plain text (no Markdown) like the rest of the bot, so examples use quotes, not backticks.
- A test checks that every command example in the guide parses with the bot's own command patterns, so the guide can't drift from the commands.
- Branched from task/mkt-phase3-publish, separate from the seasons PR; seasonal edit examples will be added to the guide when that PR lands.

**Outcome:** commit below; PR left open for review.

## 2026-12-03 · Claude Code (claude-opus-5-5) · bring up to date with #8
**Prompt** (verbatim):
> fix the scheduler nit too then lets bring all to per before main merge to main before moving forward to the next feature

**Decisions:**
- Merged `task/mkt-phase3-publish` (review fixes) into this branch with a merge commit, so the stack keeps its history.
- Guide wording follows the fixes: a safety review now shows "(checked)" on Approve, Now and Skip; the seller example uses a full name ending at a comma, which the parser now keeps out of the public notes.

**Outcome:** merge commit and guide update below.
