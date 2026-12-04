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
