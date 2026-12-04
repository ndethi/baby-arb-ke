# Prompt log: task/fellowship-architecture-doc

## 2026-12-04 · Claude Code (claude-opus-5-5) · fellowship architecture README
**Prompt** (verbatim):
> put out a technical readme/ architecture doc for use for a cohort application to show how we have designed this solution and how its working for smes(babyreshopKE) no need to name names, you get it figure out how to structure this as per best practice - specifically targetting the openAI fellowship program, ask me clarifying questions

**Decisions** (from four clarifying questions, all answered with the recommended option):
- Scope: the marketing engine leads; the paused sourcing pipeline gets one section as the upstream half.
- Anonymity: the shop and admins are described generically; no shop name, handles, account IDs or admin IDs in the doc. The repo's own file paths are kept as links.
- Model layer: described as it is (free OpenAI-compatible endpoints behind `llm.py`, daily cap, degraded mode), plus a separately labelled roadmap for stronger models, structured outputs and an eval harness.
- Evidence: aggregate counts only, read from the live SQLite database (read-only): listings, verdicts, timings for the one fully automated item, publications, llm_calls, spend. No personal data copied. Small sample stated plainly; no sales effect claimed. An estimate of manual minutes per item was removed because there was no data for it.
- Structure: TL;DR, problem, goals/non-goals, overview diagram, operator sequence, model-boundary table, guardrails, state machine, ops/cost, build process, results, lessons, roadmap, upstream pipeline, generalisation. Mermaid diagrams so GitHub renders them.
- The build process names "an AI coding agent" rather than a product.

**Outcome:** `docs/fellowship/ARCHITECTURE.md` and this log; PR to main for review.

## 2026-12-04 · Claude Code (claude-opus-5-5) · harness section
**Prompt** (verbatim):
> one pushback here is that we skipped the harness involvement which is important in this conversation to show the engineering capabilities - could we include that under a harness section if you reckon that thas something we can use

**Decisions:**
- Section 9 replaced by "The harness": a build harness in four layers (context, workflow, enforcement, human gate) with a diagram and an artifact table; a runtime harness (launchd bot and tick, llm.py, agent-runtime cron jobs, CLI); evidence; the story of how the harness changed; testing.
- Evidence is counted from the repo and the cron job list, not estimated: 42 gate records (8 FAIL), 9 prompt logs, 13 skills, 596 tests, ~925 completed scheduled runs across 10 now-paused jobs, spec to Phase 3 in 8 days across 5 PRs.
- The October no-demo-data audit is told as the turn from autonomous agents to a spec-first, gated harness, because that is what happened and it shows judgement about agent failure modes.
- The harness is described as model-agnostic, with a note that prompt logs record the agent and model; no chat IDs or job origins copied.

**Outcome:** commit below, pushed to PR 11.
