# PR review guides: the marketing engine stack

Written 2026-12-02 for Watson. One section per open PR, in merge order. Each section says
what the PR does, what to read first, what could go wrong, and how to check it.
Sub-agent review verdicts are at the end.

## Merge order and how to merge

```
#2  task/repo-cleanup            -> main
#3  task/phase0-no-demo-data     -> task/repo-cleanup
#4  task/marketing-engine-spec   -> main            (independent; merge any time)
#5  task/mkt-phase0-foundations  -> task/phase0-no-demo-data
#6  task/mkt-phase1-drop-preview -> task/mkt-phase0-foundations
#7  task/mkt-phase2-identify     -> task/mkt-phase1-drop-preview
#8  task/mkt-phase3-publish      -> task/mkt-phase2-identify
#9  task/mkt-seasons             -> task/mkt-phase3-publish   (held: merge when you want seasons)
#10 task/mkt-help                -> task/mkt-phase3-publish
```

- Use **"Create a merge commit"**, not squash or rebase. Squashing a lower PR rewrites its
  commits, and every PR above it then shows the whole stack again as conflicts.
- Merge bottom-up. After merging #2, GitHub retargets #3 to `main` when the
  `task/repo-cleanup` branch is deleted (tick "Delete branch" after merging). Then #3, and so on.
- #4 (the spec) is not in the stack, but `AGENTS.md` (from #5) points to
  `docs/marketing/ENGINE_SPEC.md`, so merge #4 before or with #5.
- #1 (`weekly-brief-2026-06-22 -> master`) targets the old `master` branch. Its brief is
  already in #2 (`docs/progress/sourcing_brief_2026-06-22.md`). Close it unmerged.
- The bot runs from this working copy on `task/mkt-phase3-publish`. Merging on GitHub does
  not touch it. After #8 merges, switch the bot to `main` (`git switch main && git pull`,
  then `launchctl kickstart -k gui/$(id -u)/ke.babyreshop.bot`) and point GitHub Pages at
  `main` `/docs`.
- Every PR has a PASS gate record in `docs/audit/gates/` and a prompt log in
  `docs/audit/prompts/`. The prompt log is the quickest way to see why something changed.

Sizes are large (about 26,000 added lines in total), but much of it is `poetry.lock`,
golden PNGs, sourcing-brief docs and tests. The guides point at the files that matter.

---

## #2 chore(repo): clean up repo, add pre-push gate, skills and live data plan

**+8,487 / -79, 67 files, 23 commits.** About 2,400 lines are `poetry.lock`, about 600 are
sourcing-brief docs, and about 4,000 are the ops scripts Hermes cron jobs used to run, now
tracked so they can be reviewed.

**What it does**
- Tracks the previously untracked ops scripts (`scripts/*.py`, `scripts/sourcing/`) and
  `devops/sourcing_brief_implementation.py`.
- Adds the pre-push gate: `scripts/pre_push.sh`, `scripts/verify_gate_record.sh`,
  `scripts/check_commit_msg.py`, `.githooks/`.
- Adds the dev-lifecycle, pre-push and release skills (`docs/skills/`, symlinked from `.claude/skills/`).
- Bumps dependencies with known CVEs and commits `poetry.lock`.
- Applies ruff safe fixes. Moves a demand report copy from `/tmp` to `data/cache`.
- Adds `docs/live_scraping_plan.md` and records the pausing of the demo-fed cron jobs.

**Read first**
1. `scripts/pre_push.sh` and `scripts/verify_gate_record.sh`: this is the gate every later PR passed.
2. `.githooks/pre-push`: refuses pushes to `main`/`master`.
3. `docs/live_scraping_plan.md`: decisions on eBay, Jiji and scrapers.
4. `.gitignore`: runtime data, `.env`, backups.

**Watch for**
- The ops scripts are legacy code with lint debt. The gate runs ruff on them as advisory only.
  They were not rewritten here (#3 removes their demo data).
- Make sure nothing in `scripts/` holds a credential. The gate's secret scan passed, but
  these files came from outside the repo.

**Check**
```bash
git switch task/repo-cleanup && poetry install && poetry run pytest -q
```

---

## #3 fix(demand): phase 0, return UNKNOWN instead of demo data

**+843 / -1,178, 30 files.** Mostly deletions of demo values.

**What it does**
- Collectors and the aggregator return UNKNOWN with a reason when a source is unavailable,
  instead of demo numbers (AGENTS.md: "Never fabricate market data").
- The KE resale price aggregator abstains instead of inventing a price.
- The eBay priority sourcer no longer returns mock listings.
- Demo-era cache entries and stale FX are kept out of alerts.
- `tests/test_ops_scripts.py` asserts the ops scripts emit no demo values or default scores.

**Read first**
1. `src/baby_arb/demand/collect.py` and `src/baby_arb/demand/cache.py`.
2. `scripts/aggregator_top5.py` (abstain path).
3. `tests/test_ops_scripts.py`.

**Watch for**
- Any code path that still falls back to a constant when a source fails. Grep for numbers
  near "default", "demo", "baseline", "mock".
- The arbitrage pipeline is paused, so this PR does not change anything that runs today.

---

## #4 docs(marketing): add marketing engine spec v1.1

**+531, 1 file:** `docs/marketing/ENGINE_SPEC.md`.

The spec everything from #5 to #10 was built against. Per `AGENTS.md` it wins where it
disagrees with older docs. Reading sections 2 (principles and hard rules), 3 (phases) and
4 (content calendar) is enough to review the code PRs.

Known gaps between the spec and what was built (worth a follow-up docs PR, not a blocker):
- Phase 3 TikTok: built as inbox drafts through the Content Posting API (pending TikTok's
  review), not as files sent to the admin.
- Studio template, seasonal looks, label photos and set detection are not in the spec.

---

## #5 feat(marketing): phase 0 foundations

**+2,007 / -149, 44 files.**

**What it does**
- Alembic migrations (`migrations/`, `0001_marketing_foundations.py`) and the posting
  tables (`src/baby_arb/posting/tables.py`, `store.py`).
- The never-sell safety screen (`posting/screen.py`): keyword and category BLOCK list.
- The LLM gateway (`marketing/llm.py`): every model call goes through it, with a daily USD
  cap and a call log (`llm_calls`). Provider is OpenRouter.
- The admin-only Telegram bot (`marketing/bot/app.py`, `auth.py`): `/ping`, `/help`,
  everyone else ignored.
- Commit-message check now matches commitlint (body and subject case).
- Clears mypy strict errors that kept CI red.

**Read first**
1. `src/baby_arb/marketing/llm.py`: the cap check must happen **before** the call, and a
   failed call must still be logged.
2. `src/baby_arb/marketing/bot/auth.py`: the allow-list.
3. `src/baby_arb/posting/screen.py`: BLOCK must never be approvable.
4. `migrations/versions/0001_marketing_foundations.py`.

**Watch for**
- Stranger messages: `tests/test_marketing_bot.py` covers them being ignored.
- `tests/test_marketing_guardrails.py`: the engine's hard rules as tests.

---

## #6 feat(marketing): phase 1 drop, preview, approve and content calendar

**+6,266 / -96, 48 files.** The biggest code PR.

**What it does**
- Listing state machine (`marketing/states.py`): INTAKE → PREVIEW → APPROVED → SCHEDULED → LIVE, plus REJECTED/BLOCKED.
- Content calendar (`marketing/calendar.py`, `config/calendar.yaml`): proposes slots, no model calls.
- Drop-line parsing (`intake.py`), caption drafts (`captions.py`), the edit language (`edits.py`, a closed list of operations).
- Rendering with Playwright and Jinja (`render/static.py`, `assets/templates/listing.html.j2`)
  plus creative checks as code (`render/checks.py`): text size, one CTA, price and code visible.
- The pipeline (`pipeline.py`) and the slot tick (`tick.py`).
- Bot wiring (`bot/handlers.py`, `bot/cards.py`) and the `mkt` CLI.
- A launchd installer for the bot (`scripts/install_bot_launchd.sh`) and a test flag on listings (`#test`).

**Read first**
1. `src/baby_arb/marketing/states.py`: allowed transitions.
2. `src/baby_arb/marketing/pipeline.py` `intake_drop` and `apply_edit`: the price is the
   admin's; check nothing writes `price` except the admin's own line or a `set_field` edit
   the admin asked for.
3. `src/baby_arb/marketing/edits.py`: unmappable text must produce a clarifying question,
   never a guess.
4. `src/baby_arb/marketing/tick.py`: what happens at slot time and when a slot is missed.

**Watch for**
- Golden PNG tests (`tests/golden/darwin/`) are macOS-only. On Linux CI they are skipped,
  so render regressions only show up on the Mac.
- `scripts/install_bot_launchd.sh` writes to `~/Library/LaunchAgents`. Read it before running it.

**Check**
```bash
poetry run pytest -q tests/test_marketing_pipeline.py tests/test_marketing_calendar.py tests/test_marketing_edits.py
```

---

## #7 feat(marketing): phase 2 identify items from photos and look them up

**+2,075 / -62, 31 files.**

**What it does**
- Vision model ID (`identify.py`): brand, model, category, confidence. 0.8 or higher fills
  fields marked "(auto)"; below that the bot asks.
- Item lookup through the Brave Search API (`lookup.py`), reading shop pages product-first.
- CPSC recall check by brand and model (`recall.py`): PASS / REVIEW / BLOCK, unknown counts as REVIEW.
- Looked-up details shown on the graphic and in captions.
- Migration `0004_listing_details.py`.

**Read first**
1. `src/baby_arb/marketing/recall.py`: a lookup failure must give REVIEW, never PASS.
2. `src/baby_arb/marketing/lookup.py`: never fabricate. Looked-up prices are a reference
   for the admin only and must never become the listing price.
3. `src/baby_arb/marketing/identify.py`: the admin's words override the model.

**Watch for**
- `BRAVE_SEARCH_API_KEY` lives in `.env` only (`.env.example` has the name, no value).
- Tests mock HTTP with respx. No live calls in tests.

---

## #8 feat(marketing): publish to instagram and facebook, reels, sold, and seller listings

**+4,768 / -103, 54 files.**

**What it does**
- Publishing (`publish.py`): Instagram feed post and Reel through the Content Publishing
  API, Facebook Page photo post through the Graph API. One retry, then files to the admin.
  Every attempt is written to `publications`.
- Sold, collected and back (`inventory.py`), SOLD graphic, `/stock`. Migration `0006_sales.py`.
- Seller listings (`sellers.py`): WhatsApp, consent, fee code, and a job that deletes the
  seller's personal details 30 days after SOLD. Migration `0007_sellers.py`.
- Reel video (`render/reel.py`): layered video built with FFmpeg from the rendered frames.
- Label photos for exact recalls, set and price-list reading, bottles moved to REVIEW.
- Studio template (`assets/templates/studio.html.j2`), now the default for new listings.
- TikTok inbox drafts (`tiktok.py`): Login Kit + Content Posting API upload, clean video,
  5 drafts a day, off by default (`TIKTOK_DRAFTS_ENABLED`). `mkt tiktok-draft` sends one now.
- The GitHub Pages site (`docs/site/`): home, privacy, terms, TikTok login return page,
  and TikTok's verification file.

**Read first**
1. `src/baby_arb/marketing/publish.py`: retry once, never loop; test listings never publish.
2. `src/baby_arb/marketing/tick.py`: only QUEUED rows the admin approved publish.
3. `src/baby_arb/marketing/sellers.py`: the purge job and the consent gate before a buyer gets the seller's WhatsApp.
4. `src/baby_arb/marketing/tiktok.py`: the token file stays in gitignored `data/cache/`; no Direct Post.
5. `docs/site/tiktok-callback.html`: it must send nothing anywhere (the code only stays on screen).

**Watch for**
- Seller personal data: confirm nothing logs a seller's WhatsApp number.
- The TikTok verification file in `docs/site/` is a public string, not a secret.
- Live-proven: P-0005 went live on Instagram (post and Reel) and Facebook on 2026-11-29.
  Not yet proven live: `sold` on a real item, a real seller listing.

---

## #9 feat(marketing): seasonal looks from a drop tag or an edit (held)

**+651 / -19, 11 files.** Base: #8.

**What it does:** a `#xmas` (or `#easter`, `#offer`, …) tag on the drop line, or an edit
like "christmas look", gives the studio graphic seasonal colours, a ribbon and edge
decorations, plus a caption line and hashtag. Ten themes in `render/seasons.py`, with
date-window hints. A season never changes the price and never adds discount wording.

**Read first:** `render/seasons.py`, then the `set_season` op in `edits.py`.

**Watch for:** contrast on the ribbon (tested), decorations kept off the header and price.

---

## #10 feat(bot): interactive /help guide with topic pages and a to-do list

**+449 / -13, 7 files.** Base: #8.

**What it does:** `/help` opens a button menu of topics. Each page is a short
step-by-step guide, replaced in place when a button is tapped. "What's waiting on me?"
lists what needs the admin, read from the database. Read-only.

**Read first:** `bot/guide.py` (the page wording is what admins see).
`tests/test_marketing_guide.py` checks every command example parses with the bot's own patterns.

If #9 lands first, add its edit examples ("christmas look", `#xmas`) to the "Fix a preview" page.

---

## Sub-agent review verdicts

Reviewed 2026-12-02 by a reviewer sub-agent working in an isolated worktree (read-only,
nothing posted to GitHub). The main session re-checked the #6 and #8 findings against
the code; they hold.

| PR | Verdict | Why |
|---|---|---|
| #2 repo-cleanup | Approve with nits | Gate and hooks sound. Adds a `--dry-run` demo path in `cli.py` that #3 removes: merge #2 and #3 together. |
| #3 no-demo-data | Approve | UNKNOWN with a reason everywhere; no demo fallbacks left. |
| #4 engine spec | Approve with nits | Docs only; known gaps listed above. |
| #5 foundations | Approve with nits | Cap checked before the call, failed calls logged, allow-list right. |
| #6 drop/preview | **Changes requested** | ⏩ Now and ⏭ Skip silently clear a REVIEW; the Telegram token can reach the bot log. |
| #7 identify | Approve with nits | Recall matching can miss a recalled family. Lookups never touch price. |
| #8 publish | **Changes requested** | Retry can double-post; `mkt publish` skips approval checks; seller surname can leak into captions. |
| #9 seasons | Approve with nits | Price untouched; short edit words can switch a season on. |
| #10 help | Approve | Read-only, admin-checked. |

Tests: 493 passed at #8's tip, 546 at #9, 524 at #10, 0 failures (macOS, golden PNGs ran).
`ruff check src tests` clean at #8.

### Should-fix before merging (all six fixed on `task/mkt-phase3-publish`, 2026-12-02)

Each is fixed with tests in its own commit on #8's branch; see the branch prompt log.
On the open review (1), the fix also labels ⏩ Now and ⏭ Skip "(checked)" while a review
is open, so a checked item can still be posted now.

1. **#6 REVIEW cleared without an explicit override.** `pipeline.py` `_check_approvable`
   sets `override_by` on an un-overridden REVIEW for ⏩ Now and ⏭ Skip as well as
   ✅ Approve (checked). A "possible recall" item could go live from one ⏩ tap. Fix: only
   the labelled Approve or an explicit override may set `override_by`.
2. **#6 bot token in logs.** `bot/send.py` raises httpx errors whose text includes the
   `bot<token>` URL, and the tick loop logs `str(exc)`. A 400/403 from Telegram writes the
   token to `~/Library/Logs/babyreshop/bot.log`. Fix: redact the token in those errors.
   Check the existing log too.
3. **#8 duplicate public posts.** `publish.py` `_twice` retries the whole function; the
   post is created before the permalink GET. If only the GET fails, the retry posts again.
   Fix: retry only the create call; a permalink failure is non-fatal.
4. **#8 `mkt publish` bypasses approval.** It only refuses BLOCKED/REJECTED/INTAKE/SCREENED,
   so a PREVIEW item with an open REVIEW, a seller listing without consent or fee, or a SOLD
   item can be published. Fix: allow only APPROVED/SCHEDULED/LIVE.
5. **#8 seller surname leaks.** `intake.py` keeps only the first word as `seller_name`;
   `#seller 4500 Mary Wanjiku barely used` puts "Wanjiku" into the condition note, captions
   and graphic, and the 30-day purge misses it. Fix: take the name up to a separator, or
   ask for it in the seller follow-up.
6. **#7 recall partial match.** `recall.py` needs every model word in the recall text, so
   "FastAction Fold Click Connect" vs a recall for "FastAction Fold" comes back clear.
   Fix: treat a partial match as "possible" (REVIEW).

### Nits

- #2: `brief weekly` imports `devops.sourcing_brief_implementation`, but `devops/` has no `__init__.py`.
- #5: `check_commit_msg.py` rejects any capital in the subject ("add CPSC recall check"
  fails), stricter than commitlint and than AGENTS.md's own examples.
- #8: `tick.py` sets `reminded_at` before publishing, so an unexpected exception (missing
  photo, no ffmpeg) is silent until the slot turns MISSED 2 hours later.
- #8: `send_draft_now` doesn't check `is_test` (draft is private; low risk).
- #9: single words like "dad", "sale", "school", "kenya" in an edit can switch a season on;
  the "offer" theme's wording suggests a discount while the price stays the same.
- #10: tapping the same help button twice sends a duplicate message.

### Not fully reviewed

Ops scripts in #2/#3 (grepped for credentials and demo fallbacks only), `devops/`,
migrations other than 0007, the render code and templates, `calendar.py`, most of
`handlers.py`, `lookup.py` and `identify.py`, seasons geometry, CI workflows.
