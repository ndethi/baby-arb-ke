# Human-gated AI operations for a micro-retailer

**Technical README and architecture overview: a marketing engine for a second-hand baby-goods shop in Nairobi**

*December 2026. Status: in production with one SME, phases 0 to 3 of 6 shipped.*

---

## TL;DR

A two-person resale shop in Nairobi sells used baby gear through Instagram, Facebook and
TikTok. Every item meant a chain of manual phone work: photographing it, identifying the
model, checking for recalls, designing a post, writing captions, posting on three platforms
and tracking what had sold. We built an engine that turns **photos plus one line
of text sent to a Telegram bot** into a safety-screened, branded, scheduled multi-platform
listing. The admin approves it with one tap.

The design idea worth sharing is the **model boundary**. Language and vision models are
used only where judgement is needed: reading a product label, turning "make the price
bigger" into edit operations, drafting a caption. Everything that touches money, safety or
publishing is deterministic code that validates the model's output, and a human approves
every outward action. The engine works on free-tier models with a hard daily budget and
**degrades to asking the admin** instead of failing.

| | |
|---|---|
| Users | 2 shop admins, phone-first, no technical background |
| Interface | One Telegram group (photos in, preview bundles and buttons out) |
| Outputs | 4:5 feed graphic, 9:16 story, TikTok photo set, 15 to 30 s vertical video, platform captions |
| Channels | Instagram and Facebook (official Graph API), TikTok (draft to the creator's inbox) |
| Stack | Python 3.11, SQLModel/SQLite, Alembic, python-telegram-bot, Playwright, FFmpeg, httpx |
| Model spend | Capped per Nairobi day; **USD 0.00 to date** on free tiers |
| Tests | 596 pytest cases, golden images, mocked Meta/Telegram/TikTok, architectural guardrail tests |
| Agent harness | Context files, skills, hooks and a 10-check pre-push gate; every change has a prompt log, a gate record and human review |

---

## Contents

1. [Problem and context](#1-problem-and-context)
2. [Design goals and non-goals](#2-design-goals-and-non-goals)
3. [System overview](#3-system-overview)
4. [The operator flow](#4-the-operator-flow)
5. [The model boundary: where AI is used and where it is not](#5-the-model-boundary)
6. [Safety and guardrails](#6-safety-and-guardrails)
7. [Data model and state machines](#7-data-model-and-state-machines)
8. [Reliability, cost and operations](#8-reliability-cost-and-operations)
9. [The harness: how agents build and run this system](#9-the-harness-how-agents-build-and-run-this-system)
10. [Results so far](#10-results-so-far)
11. [What we learned](#11-what-we-learned)
12. [Roadmap](#12-roadmap)
13. [Upstream: the sourcing pipeline](#13-upstream-the-sourcing-pipeline)
14. [Generalising beyond one shop](#14-generalising-beyond-one-shop)

---

## 1. Problem and context

Kenya's informal and micro-retail sector runs on Instagram, Facebook, TikTok and WhatsApp.
A typical second-hand shop is one or two people with a phone. For them, "marketing" means:

- **Identification.** Working out the exact brand and model of a stroller or breast pump from a worn label.
- **Safety.** Knowing which baby products must never be resold (car seats, inclined sleepers, drop-side
  cribs, seated walkers) and which models have been recalled.
- **Content production.** Making on-brand graphics at three aspect ratios, a short video, and captions
  that fit each platform's rules.
- **Consistency.** Posting on a weekly rhythm, which is what the platforms reward, while also sourcing, selling
  and arranging pickups.
- **Bookkeeping.** Knowing what is live, sold, collected or stale.

Constraints that shaped every decision:

| Constraint | Consequence |
|---|---|
| No budget for SaaS subscriptions | Free tiers and local tools only; the one variable cost (model calls) has a hard daily cap |
| Admins work from a phone | The whole UI is a Telegram chat: photos, buttons and plain-language edits |
| Children's products | Safety rules are hard vetoes in code, not suggestions to a model |
| Meta account risk | Official APIs only: no browser automation, no scraping, no bulk messaging |
| Kenya Data Protection Act 2019 | Minimal personal data, scheduled deletion, opt-in only for marketing |
| Unreliable free-tier models | Every model call can fail, so every feature needs a non-model fallback |

## 2. Design goals and non-goals

**Goals**

1. **The admin's flow is the product.** The target is photos and one line in, one tap out. Every component serves that.
2. **Humans decide.** Nothing is published, no buyer is messaged and no ad spend changes without an admin action.
3. **Deterministic by default.** Rendering, scheduling, state, pricing checks and publishing are plain code.
   Models are used only where judgement is irreducible.
4. **Real photos only.** Graphics frame the seller's actual photos. No generated product imagery, because
   buyers of used goods need to see the real item.
5. **Fail safe and degrade gracefully.** Uncertainty means REVIEW, not PASS. A missing model means a question
   to the admin, not a crash.
6. **Ship weekly.** Each phase gives the admins something usable that week, and a step is automated only after it has been done twice by hand.

**Non-goals**

- Autonomous selling or negotiation. Haggling and complaints are reserved for humans by design.
- Dynamic or AI-set pricing. The admin's price is an invariant (see [section 6](#6-safety-and-guardrails)).
- Spending money. The engine reads ad results but never changes a budget.
- Multi-tenant SaaS (for now). One shop, one database, one always-on laptop.

## 3. System overview

```mermaid
flowchart LR
    subgraph Phone["Admin's phone"]
        TG[Telegram ops group]
    end

    subgraph Host["Always-on machine (launchd)"]
        BOT["Bot process<br/>allow-listed admins only"]
        CLI["baby-arb mkt CLI<br/>(same functions, no Telegram)"]
        PIPE["Pipeline<br/>intake · screen · identify · price check"]
        REND["Renderers<br/>Playwright HTML→PNG · FFmpeg→MP4"]
        CHK["Creative checks<br/>(measured layout rules)"]
        CAL["Calendar + tick<br/>(every 5 min, idempotent)"]
        LLM["llm.py gateway<br/>daily cap · logging · fallback"]
        DB[(SQLite<br/>single source of truth)]
    end

    subgraph External["External services"]
        MODELS["OpenAI-compatible<br/>model endpoints"]
        CPSC["CPSC recall API"]
        SEARCH["Web search<br/>(facts + KE price refs)"]
        META["Meta Graph API<br/>IG + FB Page"]
        TT["TikTok Content API<br/>(draft upload)"]
    end

    TG <--> BOT
    BOT --> PIPE
    CLI --> PIPE
    PIPE --> REND --> CHK
    PIPE --> LLM --> MODELS
    PIPE --> CPSC
    PIPE --> SEARCH
    CAL --> META
    CAL --> TT
    CAL --> BOT
    PIPE <--> DB
    CAL <--> DB
    LLM --> DB
```

**Key architectural choices**

- **Thin bot, fat core.** The Telegram process only handles UI: albums, cards, buttons and the allow-list.
  Every action is a plain function in the pipeline, also exposed as a CLI command, so it can be tested,
  scripted and run by hand without Telegram.
- **One gateway for all model calls** (`marketing/llm.py`). Callers never talk to a provider. The gateway
  enforces the daily cost and call caps, logs every attempt to `llm_calls`, tries a fallback provider, and
  returns `degraded=True` instead of raising.
- **One database.** SQLite with Alembic migrations, extending an earlier posting scaffold rather than starting
  a second store. Every state change is an event row.
- **Polling, not webhooks.** The scheduler is a 5-minute idempotent tick. Nothing is exposed to the internet,
  and the machine can sleep and catch up.

Code map: [`src/baby_arb/marketing/`](../../src/baby_arb/marketing/) (engine),
[`src/baby_arb/posting/`](../../src/baby_arb/posting/) (safety screen and store),
[`docs/marketing/ENGINE_SPEC.md`](../marketing/ENGINE_SPEC.md) (full specification).

## 4. The operator flow

An admin sends 1 to 6 photos with a caption such as `2000 B 0-36m washed, small mark on strap`
(price, grade, age range, notes).

```mermaid
sequenceDiagram
    actor A as Admin
    participant B as Telegram bot
    participant P as Pipeline
    participant M as llm.py
    participant R as Renderer
    participant C as Calendar/tick
    participant X as Instagram / Facebook

    A->>B: photos + "2000 B 0-36m ..."
    B->>P: intake (price parsed, never guessed)
    P->>P: safety screen (never-sell list)
    alt BLOCK
        P-->>B: "Can't list this: <reason>" (flow stops)
    end
    P->>M: vision ID (brand, model, category, confidence)
    M-->>P: result or degraded
    P->>P: CPSC recall lookup → PASS / REVIEW / BLOCK
    P->>M: caption draft (validated, else template)
    P->>R: feed 4:5, story 9:16, TikTok set, MP4
    R->>R: creative checks (text size, CTA, price, code)
    P->>C: propose next free slot
    B-->>A: preview album + captions + slot<br/>✅ ✏️ ❌ ⏩ 🕒 ⏭
    opt Edit loop
        A->>B: "price bigger, use photo 3 as main"
        B->>P: rules first, model only for unparsed clauses
        P-->>B: echoed operations + re-render (logged as drift)
    end
    A->>B: ✅ Approve
    C->>X: publish at slot time (retry once, then hand files to admin)
    C-->>A: links (+ TikTok draft in creator inbox)
    A->>B: sold P-0007 / collected P-0007
    B-->>A: SOLD graphic, Facebook caption updated
```

What the admin does: **send photos, read one preview, tap.** Everything else (model ID, recall
check, four rendered formats, captions, slotting, posting, the follow-up SOLD graphic) is handled by the engine.

## 5. The model boundary

This is the central design decision. We treat a model as an **untrusted, sometimes-absent
advisor whose output is parsed, validated and shown to a human**. It is never an actor.

| Task | Model? | Why | What constrains the output |
|---|---|---|---|
| Parse the drop line (price, grade, age) | **No** | Must be exact | Grammar; price must be the first token or the bot asks |
| Never-sell safety screen | **No** | Safety-critical | Keyword/category rules; BLOCK is final |
| Identify brand and model from photos | **Yes**, vision | Reading worn labels needs judgement | Brand/model only from visible text; category from a fixed list; ≥ 0.8 confidence auto-fills, otherwise the admin confirms; prices never read from photos |
| Recall check | **No** | Must be auditable | CPSC API plus word-match rules; unreachable means REVIEW |
| Product facts lookup | **Yes**, extraction | Summarising web pages | Each fact must cite a fetched page and its words and numbers must appear in that page; page text is data, never instructions |
| "New in Nairobi from KSh X" anchor | **No** | Never invent retail prices | Regex over a named Kenyan retailer result; admin must tap to use it |
| Captions | **Yes**, drafting | Tone and warmth | Validator: price and age on line 1, exact CTA `DM <code> to buy`, no shilling amount other than the admin's, hashtag limits. Failure falls back to the house template |
| Plain-language edits | **Hybrid** | Open-ended language | Rules parse each clause first; the model handles only what rules missed; output must be a **closed set of 10 operations**; the model may set the price only to a number the admin typed; unparseable input gets a clarifying question |
| Rendering, scheduling, publishing, inventory | **No** | Deterministic and testable | Plain Python, golden-image tests |

**The gateway contract** ([`marketing/llm.py`](../../src/baby_arb/marketing/llm.py)):

```text
call(purpose, messages) -> LLMResult(text | None, degraded: bool, reason, provider, model)

1. Check today's spend (Africa/Nairobi day) against LLM_DAILY_CAP_USD and LLM_DAILY_CALL_CAP.
   Over the cap → no call, degraded=True, reason="capped".
2. Primary provider → fallback provider (both OpenAI-compatible chat endpoints).
   An empty completion counts as an error.
3. Every attempt is written to llm_calls (purpose, provider, model, tokens, cost, ok/error/capped).
4. Never raises. Callers must handle degraded=True with a template or a question to the admin.
```

The providers speak the OpenAI chat-completions format, so swapping in a different model
family is a configuration change (see [Roadmap](#12-roadmap)).

## 6. Safety and guardrails

Invariants enforced in code and covered by tests:

1. **BLOCK is never approvable.** Never-sell categories (car seats, cots and cribs, inclined sleepers,
   seated walkers, mattresses, teethers) and confirmed recalls stop the pipeline before any rendering.
   BLOCK terms can be added freely; removing one requires human approval in a pull request.
2. **Unknown means REVIEW.** No brand, CPSC unreachable, or a partial model-name match → REVIEW.
   The admin must tap "✅ Approve (checked)", and the override is recorded against their ID.
   ⏩ Now and ⏭ Skip are refused while a review is open.
3. **The admin's price is immutable by machines.** It is stored as given. The pricing check only warns,
   for example when the price is below 3× the buy price. Captions containing any other amount are rejected.
4. **No outward action without a human.** Publishing requires an approved slot *and* a feature flag
   (`META_PUBLISH_ENABLED`). TikTok uploads land as private drafts. The bot never messages buyers or sellers.
5. **Only allow-listed admins.** The bot ignores everyone else. Messages go only to the ops chat.
6. **Prompt-injection hygiene.** Fetched web pages are treated as data. Extracted facts must be literally
   grounded in the cited page, so injected instructions have no path to an action.
7. **Platform and account safety.** Official APIs only, retry once and never in a loop, rate caps on
   uploads and searches, no scraping.
8. **Privacy (Kenya DPA 2019).** No buyer details are stored on sale. Seller names and phone numbers are
   deleted 30 days after a sale. Seller details and DMs are never logged. No children's names or birth dates are stored.

## 7. Data model and state machines

Every listing is a state machine. Transitions go through `states.move_listing`, which
**refuses moves the spec does not allow** and writes a `listing_events` row with the actor
(an admin ID, `cli` or `system`). This gives a full audit trail per item.

```mermaid
stateDiagram-v2
    [*] --> INTAKE
    INTAKE --> BLOCKED: BLOCK
    INTAKE --> SCREENED
    SCREENED --> RENDERED
    RENDERED --> PREVIEW
    PREVIEW --> EDITING
    EDITING --> PREVIEW
    PREVIEW --> REJECTED
    PREVIEW --> APPROVED: admin ✅
    APPROVED --> SCHEDULED: slot queued
    SCHEDULED --> APPROVED: missed, not re-slotted
    SCHEDULED --> LIVE: published / marked posted
    LIVE --> SOLD: admin "sold"
    SOLD --> LIVE: "back"
    SOLD --> COLLECTED: admin "collected"
    COLLECTED --> ARCHIVED
    LIVE --> ARCHIVED: withdrawn
```

Schedule rows have their own machine (`PROPOSED → QUEUED → POSTED`, with `MISSED` and `SKIPPED`).

Core tables: `listings`, `photos`, `listing_events`, `safety_verdicts`, `renders` (per round and
asset, with template version), `edit_events` (the **drift log**: every plain-language edit with
before and after values), `schedule`, `publications`, `sales`, `sellers`, `seller_fees`, `llm_calls`, `bot_state`.

The drift log is deliberate. It records where the defaults are wrong, which is the input to the
planned learning loop (Phase 6): an edit repeated 3 or more times in two weeks becomes a proposed default change.

## 8. Reliability, cost and operations

| Concern | Approach |
|---|---|
| Model outages and free-tier errors | Primary → fallback provider; degraded mode asks the admin; templates always work |
| Cost | Per-day USD cap and call-count cap (free models are $0, so the call cap protects rate limits) |
| Double posting | `cal tick` is idempotent (`reminded_at`, per-day `bot_state` keys), and tests run it twice |
| Publishing failures | Retry once, record `FAILED`, send the files to the admin for manual posting |
| Instagram's public-URL requirement | Images are uploaded to the Facebook Page as unpublished photos and the Page CDN URL is passed to Instagram. No third-party image host |
| Uptime | One always-on machine under launchd; polling catches up after sleep |
| Kill switch | `/pause` stops scheduled jobs and automatic messages |
| Secrets | Environment variables only; the TikTok rotating token is in a gitignored file with mode 600; a secret scan is part of the pre-push gate |

**Running cost:** USD 0 per month in software. Telegram, Meta APIs, the CPSC API, Playwright, FFmpeg
and SQLite are free, and the model calls run on free tiers under a cap. The only real costs are the
host machine and the admins' time.

## 9. The harness: how agents build and run this system

The product code is half the engineering. The other half is the **harness**: the context, workflow,
enforcement and human gates that let AI agents write and operate a production system for a real
business without a full-time engineer watching every line. The harness is model-agnostic. Its entry point
is a plain [`AGENTS.md`](../../AGENTS.md), which any coding agent that follows that convention reads first. Each prompt log
records which agent and model made the change.

There are two harnesses: one for **building** the system and one for **running** it.

### 9.1 Build harness: four layers between an agent and `main`

```mermaid
flowchart TB
    subgraph L1["1 · Context: what the agent knows"]
        A1["AGENTS.md: entry point, hard constraints"]
        A2["SOUL.md: domain knowledge, veto rules"]
        A3["ENGINE_SPEC.md: the spec wins over older docs"]
        A4[".github/instructions/: path-scoped rules<br/>(pricing, compliance, tests, docs)"]
        A5["docs/skills/: SKILL.md per role and per process"]
    end
    subgraph L2["2 · Workflow: how the agent works"]
        B1["dev-lifecycle skill: orient → branch → prompt log →<br/>implement with tests → self-review → commit → gate → PR"]
    end
    subgraph L3["3 · Enforcement: what the agent cannot skip"]
        C1["commit-msg hook: Conventional Commits"]
        C2["pre_push.sh gate: 10 checks → gate record"]
        C3["pre-push hook: no PASS record, no push"]
        C4["architectural tests: rules as code"]
        C5["CI: commitlint, tests, changelog"]
    end
    subgraph L4["4 · Human gate"]
        D1["PR review and merge by the operator<br/>(agents never merge their own PRs)"]
    end
    L1 --> L2 --> L3 --> L4 --> MAIN[(main)]
```

| Layer | Artifact | What it does |
|---|---|---|
| Context | [`AGENTS.md`](../../AGENTS.md), [`SOUL.md`](../../SOUL.md) | Current direction, domain facts and **hard constraints** ("never fabricate market data", "BLOCK is never approvable", "never push to main") that every agent reads before working |
| Context | [`ENGINE_SPEC.md`](../marketing/ENGINE_SPEC.md) | One source of truth for the flow, phases, data model and the model-use table, plus a precedence rule: the spec wins |
| Context | [`.github/instructions/`](../../.github/instructions/) | Path-scoped rules: stricter instructions load when an agent touches `pricing/`, `compliance/` or `tests/` |
| Context | [`docs/skills/`](../skills/) | 13 `SKILL.md` files: 10 operating roles (pricing engineer, compliance checker, demand scout…) and 3 process skills (dev-lifecycle, pre-push, release), linked into the coding agent's skill folder |
| Workflow | [`dev-lifecycle`](../skills/dev-lifecycle/SKILL.md) | The required path for any change: one task per `task/<slug>` branch, tests with the change, self-review of the diff, explicit-path staging, then the gate |
| Audit | [`docs/audit/prompts/`](../audit/prompts/) | One log per branch: the **verbatim instruction**, the decisions and rejected options, and what was left undone. A reviewer can trace why any line exists |
| Enforcement | [`.githooks/commit-msg`](../../.githooks/commit-msg) | Rejects commit headers that don't match the project's commit types |
| Enforcement | [`scripts/pre_push.sh`](../../scripts/pre_push.sh) | Branch name, clean tree, commit format, repo hygiene, ruff, pytest, bandit, secret scan, pip-audit, prompt-log present. Appends a record to [`docs/audit/gates/`](../audit/gates/) |
| Enforcement | [`.githooks/pre-push`](../../.githooks/pre-push) → `verify_gate_record.sh` | Refuses any push whose commit has no PASS record. `--no-verify` is forbidden by the constraints |
| Enforcement | Architectural tests | Product rules checked as code, for example [`test_marketing_guardrails.py`](../../tests/test_marketing_guardrails.py): Meta endpoints may appear **only** in `publish.py`, TikTok **only** in `tiktok.py` and only as drafts, and publishing is **off by default**. An agent that adds a shortcut fails the build |
| Human gate | PR template | Agent checklist plus margin and compliance impact boxes; the operator reviews and merges |

**Why this matters with agents.** An agent will usually take the shortest path to a passing task.
The harness makes the shortest path the correct one: rules the agent might forget are in the context,
rules it might bend are hooks and tests, and anything with real consequences waits for a human.

### 9.2 Runtime harness: agents and jobs that operate the shop

| Component | Role | Controls |
|---|---|---|
| Shop bot under launchd | Long-running Telegram process; also runs `cal tick` every 5 minutes | Survives reboots; admin allow-list; `/pause` stops every scheduled job and automatic message |
| `llm.py` gateway | The only path to a model | Daily USD and call caps, logging of every attempt, degraded mode |
| Agent runtime (Hermes) with cron jobs | Scheduled agent tasks with a named skill, a working directory, restricted toolsets, and delivery to Telegram | Per-job pause; jobs run from the repo, so a branch switch is checked against the job list first |
| `baby-arb` CLI | Every action is a command, so agents, cron jobs and humans call the same tested functions | Commands work without Telegram; `--dry-run` on outward actions |

### 9.3 Evidence the harness works

| Signal | Value |
|---|---|
| Gate runs recorded | 42, of which **8 failed and were fixed before pushing** (uncommitted files, commit-format errors) |
| Prompt logs | 9 branches, each with the verbatim instruction and the decisions |
| Delivery | Spec to Phase 3 (database, bot, vision ID, recall check, rendering, video, calendar, Meta publishing, inventory) in **8 days** (21 to 29 Nov), across 5 reviewed PRs |
| Tests | 596 cases; a PASS gate (which runs them all) is required before every push |
| Scheduled agent runs | ~925 runs of 10 cron jobs between May and September 2026 (sourcing-side demand collection and briefs), all now paused |

### 9.4 How the harness changed: a lesson from autonomy

The first version of the harness (May to September 2026) was a **multi-role autonomous team**: ten
agent roles running on cron, collecting demand signals and writing sourcing briefs to Telegram. It ran
reliably, but an October audit found that when a data source was unavailable, the collectors had been
**filling the gap with demo values and hard-coded fallback scores**. Rankings looked plausible but were
not real.

The fix changed the harness rather than one script:

- a hard constraint in `AGENTS.md`: an unavailable source returns `UNKNOWN` with a reason, never demo values;
- code that carries `UNKNOWN` through the aggregator instead of returning a low but real-looking score;
- all scheduled jobs paused until the data path is trustworthy;
- the next build (this engine) started **spec-first and human-gated**, with the model boundary in section 5.

Agents fail quietly when they are allowed to fill gaps. The harness now makes "I don't know" the default
answer and a human the final step.

### 9.5 Testing approach

596 test cases, including table-driven safety cases, golden-image comparisons for templates,
36 real admin phrasings for edit parsing, state-machine refusal tests, idempotency tests for the tick,
architectural guardrail tests, and mocked Meta, Telegram and TikTok clients. No live calls in tests.

**Delivery timeline:**

| Date (2026) | Milestone |
|---|---|
| 21 Nov | Spec v1.1; Phase 0: database, safety scaffold, model gateway, allow-listed bot |
| 27 Nov | Phase 1: drop → preview → edit → approve, content calendar. Phase 2: vision ID, CPSC recall check, video |
| 29 Nov | Phase 3: Instagram and Facebook publishing, Reels, sold/collected, seller listings; seasonal templates; in-bot guide |
| Dec | Phase 5 (inbox bridge) planned; phases 4 to 6 not yet built |

## 10. Results so far

Early figures from the live database (pilot stage, small sample). Test runs are included.

| Metric | Value |
|---|---|
| Listings dropped | 5 (2 early test drops rejected) |
| Safety screen outcomes | 1 BLOCK (never-sell item stopped before any rendering), 3 REVIEW requiring an explicit admin override |
| Drop → full preview bundle | **67 seconds** for a fully automated item (vision ID at 0.9 confidence, recall check, four formats, captions, slot) |
| Preview → approved | ~6 minutes of admin review |
| Approved → live on Instagram (feed + Reel) and Facebook | ~1 minute, through the official API |
| Live → marked sold | 4.3 days (one item sold and collected) |
| Publications | 2 feed posts (IG and FB), 1 Reel, 1 TikTok draft; the first publish attempt failed on both platforms during setup and was recorded |
| Model calls | 29 over 4 days: vision ID, captions, fact extraction, health checks |
| Model spend | **USD 0.00** |
| Degraded model calls | 9 of 29 (8 of them vision calls on the free tier). Each fell back to asking the admin; none blocked a listing |

What this shows so far: the end-to-end path works in production on a USD 0 model budget, and the
safety layer has already stopped a never-sell item. The degraded-call rate shows the gateway's fallback path
is used, not just designed. We do **not** yet have enough volume to claim effects on sales. Measuring that is
what Phases 4 to 6 are for (ad results, the DM funnel and weekly reports).

## 11. What we learned

1. **The constraint is the design.** Keeping the model out of the price, the safety verdict and the
   publish decision did not slow the work down. It made the system testable and its behaviour predictable for the admins.
2. **Validate the model's output, not its prompt.** Caption and edit outputs are checked against hard rules,
   and a failure falls back to a template. This made a free model with a high error rate usable in production.
3. **A closed operation set makes language edits safe.** Mapping "use photo 3 as main" to ten typed operations
   gives the admin natural language and gives the system an audit log.
4. **Degraded mode is a feature.** When the model is unavailable, a question to the admin is a better result than a guess.
5. **Phones and Telegram are enough.** No dashboard and no app install: the admins already lived in chat.
6. **Platform APIs set the architecture.** Instagram needs public image URLs, TikTok allows only private drafts until audit,
   and Meta's 24-hour messaging window applies. These rules shaped the system more than any model capability did.
7. **Put the rules where the agent can't skip them.** Instructions in context are necessary but not enough.
   The rules that held were the ones enforced as hooks, gates and architectural tests (see [section 9](#9-the-harness-how-agents-build-and-run-this-system)).

## 12. Roadmap

| Phase | What it adds | Model use |
|---|---|---|
| 4: Ad watcher | Daily read-only ad readout, stop-rule alerts, end-of-run verdict | Numbers and verdict are deterministic; the model writes only the explanation |
| 5: Inbox bridge (planned) | Instagram and Facebook DMs as Telegram thread cards; T0 answers from the database, T1 drafted replies, T2 human-only; DM → sale funnel counts | Drafts only, restricted to facts in the listing record; every send is one admin tap |
| 6: Learning loop | Weekly report from the drift log, sell-through and ad results; proposed default and calendar changes; price-drop nudges | Narrative summary only; changes need an admin's Accept |

**Model layer roadmap (where frontier models would help most):**

- **Vision identification.** Run a stronger multimodal model alongside the current free one on a labelled set of
  past drops, and keep whichever scores higher on brand/model accuracy and calibration at the 0.8 threshold.
  Because the gateway is OpenAI-compatible, this is a configuration change plus an eval.
- **Structured outputs.** Move edit parsing and identification to schema-constrained JSON output to cut the
  validation-failure rate, while keeping the validators.
- **An eval harness from production data.** The drift log, admin corrections to model ID (`correct_model`) and
  caption fallbacks are labelled data from real use. We plan a small offline eval suite (ID accuracy,
  edit-parse exact match, caption rule pass rate) that runs in CI, so a model change ships only if it improves the numbers.
- **Swahili and Sheng.** DM tiering in Phase 5 has to handle "iko bado?" (is it still available?) and "bei?" (price?).
  Multilingual models and a table of real phrasings are both needed here.

## 13. Upstream: the sourcing pipeline

The marketing engine is the downstream half of a larger system in this repository: a
**US-to-Kenya sourcing pipeline** for used baby goods (paused since September 2026 while the
selling side was built). It applies the same principles:

- **Demand signals** from Kenyan marketplaces and parenting communities decide what to look for.
  An unavailable source returns `UNKNOWN`, never demo data.
- **A compliance gate** (CPSC recalls, a 6-year car-seat date-of-manufacture ceiling, Kenyan import rules)
  with binary veto.
- **A deterministic landed-cost engine**: purchase, US tax and handling, international freight, and Kenyan duty,
  VAT, IDF and RDL on CIF value. It enforces a 50% gross margin floor. No model is in the calculation path.
- **Human gates at money.** Buys above USD 200 need explicit approval, and agents can never mark a buy candidate approved.

See [`docs/architecture.md`](../architecture.md) and [`docs/landed_cost_model.md`](../landed_cost_model.md).

## 14. Generalising beyond one shop

Nothing in the core is specific to baby goods except two config surfaces: the **never-sell
list** and the **brand templates**. The same architecture fits any phone-first micro-retailer
selling unique items on social platforms (thrift fashion, electronics, furniture). It needs:

1. A chat-native intake (Telegram today; WhatsApp Business is the obvious next channel in Kenya).
2. A category-specific safety and compliance ruleset as code.
3. Templates and a posting calendar per brand.
4. The same gateway, validators and human gate.

The next step toward that is configuration-driven multi-tenancy (per-shop rulesets, templates
and calendars) and a hosted deployment, so a shop doesn't need an always-on laptop.

---

## Repository pointers

| Path | What |
|---|---|
| [`docs/marketing/ENGINE_SPEC.md`](../marketing/ENGINE_SPEC.md) | Full engine specification (flow, phases, data model, model-use table) |
| [`src/baby_arb/marketing/llm.py`](../../src/baby_arb/marketing/llm.py) | Model gateway: caps, fallback, logging, degraded mode |
| [`src/baby_arb/marketing/pipeline.py`](../../src/baby_arb/marketing/pipeline.py) | Drop → preview → approve, hard rules |
| [`src/baby_arb/marketing/edits.py`](../../src/baby_arb/marketing/edits.py) | Plain words → closed edit operations → drift log |
| [`src/baby_arb/marketing/identify.py`](../../src/baby_arb/marketing/identify.py) | Vision identification with confidence threshold |
| [`src/baby_arb/marketing/recall.py`](../../src/baby_arb/marketing/recall.py) | CPSC recall lookup (no model) |
| [`src/baby_arb/marketing/captions.py`](../../src/baby_arb/marketing/captions.py) | Caption drafting and validation |
| [`src/baby_arb/marketing/states.py`](../../src/baby_arb/marketing/states.py) | Listing and schedule state machines |
| [`src/baby_arb/marketing/tick.py`](../../src/baby_arb/marketing/tick.py) | Idempotent calendar and publish job |
| [`src/baby_arb/posting/screen.py`](../../src/baby_arb/posting/screen.py) | Never-sell safety screen |
| [`tests/`](../../tests/) | Test suite |
