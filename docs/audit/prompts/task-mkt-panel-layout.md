# Prompt log: task/mkt-panel-layout

## 2026-12-07 · Claude Code (claude-opus-5-5)
**Prompts** (verbatim):
> consider that not at present possible to bill any card so would either have to do with free tier or look for other image models that would be free, lets think through our options then before writing any further

> lets go with flux/schnel on nvidia or cf , mock up 2 / 3 variants, remember its not just for holiday graphics, also considering a refresh for the graphics in general

> go with C, cloudflare, give me the env command

> could we check what credentials we used for cloudflare in the faber repo we want to use that same account

> could i have you run this via /chrome and copy the token then i will run this from the command you have here

> done, token is in

**Decisions:**
- Gemini's free tier allows 0 image calls and billing isn't possible now, so the image
  provider is Cloudflare Workers AI FLUX.1 schnell (free daily allowance). The NVIDIA key
  is not entitled to image models (403 on every visual endpoint). Gemini stays
  selectable with IMAGE_PROVIDER=gemini.
- Cloudflare's FLUX takes only `prompt` and `steps` (width, height and seed are rejected)
  and returns a 1024x1024 JPEG; the templates crop it to cover the canvas.
- Same Cloudflare account as faber (account ID from `wrangler whoami`); a separate
  "Workers AI" token was filled in via Chrome up to the summary, and Watson created and
  copied it himself so the value never reached the session. Values: [REDACTED], entered
  by Watson into .env with a hidden prompt.
- Layout C chosen from three mock-ups (scene card, polaroid, split panel): new `panel`
  template, default for new listings; stored layouts keep their template. Photo on a
  card over the scene (AI backdrop, else blurred photo), a solid panel with title,
  condition, details, price and CTA. Story and TikTok float the panel above the app UI
  zone. Season colours per panel (PANELS); the CTA falls back to the accent when it
  would vanish into the panel (Black Friday).
- `move` edits are refused on the panel template (fixed layout); seasons and backdrops
  work on panel and studio (SCENE_TEMPLATES).

**Outcome:** see commits. Not done: golden images for panel, generating the real
library (after merge), guide copy beyond one line.

## 2026-12-07 · Claude Code (claude-opus-5-5), follow-up
**Prompt** (verbatim):
> merge once green, then generate the scenes

**Decisions:**
- The first real library (8 scenes) had toys, a cot and a poster with faces in 4 of
  them. Adding "no toys, no stuffed animals" made it worse (teddies in 3 of 3): FLUX
  schnell has no negative prompt and draws what is named. Prompts are now positive-only
  ("empty, minimalist room", no mention of babies, toys or products); a test bans those
  words. A 6-image trial with the new wording came back clean.

**Outcome:** fix commit on this branch; library regenerated after merge.

## 2026-12-07 · Claude Code (claude-opus-5-5), random scenes
**Prompt** (verbatim):
> i would rather these are generally random so images dont become too predictable and then we merge accordingly and move to the nenxt phase of the project

**Decisions:**
- Each new listing gets a random `scene_seed` at intake (secrets.randbelow; not
  security, avoids bandit B311), kept in its layout so edit rounds don't change the
  scene under the admin. Listings without a seed keep the code-based pick.
- "new background" / "different scene" moves to the next scene in the library.
- Library grown to 6 scenes per look and format so repeats are rarer.
