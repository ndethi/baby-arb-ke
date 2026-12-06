# Prompt log: task/mkt-ai-backgrounds

## 2026-12-06 · Claude Code (claude-opus-5-5)
**Prompt** (verbatim):
> merge #13 once green, then start the nano banana trial

Earlier context (task/mkt-reply-edits log): the user asked whether Nano Banana (Gemini
image model) could do poster creation because the graphics look bland.

**Decisions:**
- Scope kept inside ENGINE_SPEC's "real photos only" rule: the model draws an *empty*
  backdrop scene only. The product photo is never sent to the model and is placed on
  top unaltered by the template; price, code and CTA stay template text. Rejected:
  editing the product photo into a scene (changes the item, can misrepresent condition).
- A library, not a call per listing: `mkt backdrops make` fills
  `data/cache/backdrops/<look>/<aspect>/NN.png` (gitignored); renders pick a scene per
  listing code (stable re-renders, no model call or cost at render time). Looks are
  `everyday` plus each season; a season without scenes falls back to the existing
  blurred photo with drawn decorations.
- Calls go through `llm.generate_image` under the shared daily cap and log, at
  IMAGE_PRICE_USD per image (default 0.039 for gemini-2.5-flash-image, from Google's
  pricing page 2026-12-06). Model is configurable (IMAGE_MODEL); the key goes in a
  header, never the URL or logs.
- Off by default (BACKDROPS_ENABLED=false). Admin can switch it off per listing with an
  edit ("no ai background"); with a scene, the drawn season shapes are left out.
- Feed graphic switches from full-bleed photo to the photo card when a scene is used.
- The user adds GEMINI_API_KEY to .env themselves; no key handled here.

**Outcome:** see commits on this branch. Not done: generating real scenes (needs the
key), golden images for the scene look, guide page text.
