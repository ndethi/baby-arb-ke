# Prompt log: task/mkt-phase3-publish

## 2026-11-29 · Claude Code (claude-opus-5-5)
**Prompt** (verbatim):
> go ahead with unpublished page photos, test post is fine

(Context: proposed Phase 3a = publish approved slots to Instagram + the Facebook Page,
images reach Instagram via unpublished Page photos, kill switch META_PUBLISH_ENABLED,
one live test post to be deleted afterwards.)

**Decisions:**
- Images: feed graphic + up to 4 raw photos in the admin's order, each re-encoded as a
  1080x1350 JPEG (Instagram rejects PNG and ratios outside 4:5..1.91:1). Uploaded to the
  Page as unpublished photos; the Page's CDN URL feeds Instagram's carousel and the photo
  IDs make the Facebook post. No third-party image host.
- Page calls use the Page's own token, fetched with the system-user token: the first live
  run failed with "(#200) Unpublished posts must be posted to a page as the page itself".
  Every call carries appsecret_proof.
- Publishing happens only in `cal tick` for QUEUED (admin-approved) slots, and only when
  META_PUBLISH_ENABLED=true (default false, guardrail test). Test and seller listings still
  get the Phase 1 reminder. The slot is claimed (reminded_at) before any call so a second
  tick never double-posts; each platform is retried once, then the files go to the admin.
- Story and TikTok stay manual: after publishing, the bot sends those files and the TikTok
  caption. TikTok's API stays banned (guardrail test).
- `mkt publish CODE [--allow-test]` publishes outside the calendar for checks;
  `mkt unpublish CODE` deletes the Page post. Instagram's API refused the delete
  ("(#10) Insufficient permissions"), so Instagram posts are deleted by hand.
- Live test on P-0003 (test drop): Facebook post with 5 photos and Instagram carousel of 5
  went live, then the Facebook post was deleted; the Instagram one is left for the operator.

**Outcome:** feat(marketing) publishing commit. Not done: sold/stock, seller listings, Reels video.

## 2026-11-29 · Claude Code (claude-opus-5-5) — sold and stock
**Prompt** (verbatim):
> deleted the IG post, enable publishing and start on sold

**Decisions:**
- Publishing switched on in the operator's .env (META_PUBLISH_ENABLED=true; not in the repo).
  The deleted Instagram test post was marked DELETED in publications.
- `sold P-0007 [price] [channel]` / 💰 Sold button (now on the "is live" message): a `sales`
  row with the admin's price, else the listed price (said in the reply; never invented).
  The listing's own price is never changed. A second `sold` on a sold item corrects the
  sale. No buyer details stored.
- Sold before its slot (from a DM) is allowed from APPROVED/SCHEDULED; the slot is skipped,
  and `back` returns it to APPROVED with no slot. Otherwise `back` returns it to LIVE.
- SOLD graphic: Pillow over the latest feed render (dimmed, red SOLD band, the
  "DM to buy" bar covered with a shop line). Pillow rather than the HTML renderer keeps
  goldens untouched; sent for a story.
- Facebook: one tap prefixes "SOLD · " to the Page post through the API; `back` restores
  it. Instagram's API can't edit captions, so the bot says to do it by hand.
- `/stock`: live with days since posting, sold awaiting collection, queued. Test drops excluded.
- Fixed while testing: listings.live_at/sold_at keep no timezone, so they are stored as UTC.

**Outcome:** feat(marketing) sold commit. Not done: SOLD story via API, seller listings, Reels video.

## 2026-11-29 · Claude Code (claude-opus-5-5) — seller listings
**Prompt** (verbatim):
> great lets carry on

**Decisions:**
- Seller (declutter) path: `#seller 4500 <name> ...` now keeps the name in a `sellers` row
  (it was parsed and dropped before). Approve waits for the seller's WhatsApp, a yes/no on
  sharing it with buyers, and our fee with its M-Pesa code (`seller L-0003 0712345678 yes`,
  `fee L-0003 500 QAB12CD34E`); the preview lists what's missing. Fee amounts are the
  admin's; nothing is invented.
- The bot never messages buyers or sellers: `seller L-0003` tells the admin what they may
  share (number only with consent).
- Kenya DPA: 30 days after SOLD the tick deletes the seller's name and WhatsApp (row,
  listing and fee kept); it runs even while /pause is on; `back` cancels it. No seller
  data in logs or this file.
- Seller listings now publish like own stock once approved.

**Outcome:** feat(marketing) seller listings commit. Not done: Reels video, SOLD story via API.

## 2026-11-29 · Claude Code (claude-opus-5-5) — Reels video
**Prompt** (verbatim):
> go ahead with the reels video

**Decisions:**
- ffmpeg comes from the `imageio-ffmpeg` package (bundled binary) instead of a system
  install, so the dependency lives in pyproject.
- The video is built from the round's rendered TikTok frames, so it always matches the
  approved stills: slow 5% zoom per frame (alternating in/out so overlays line up at each
  crossfade), 0.4 s crossfades, 15-30 s, 1080x1920, 30 fps, H.264 + silent AAC (no music;
  sound is added in each app). Frames are drawn with Pillow (sub-pixel crops) and piped to
  ffmpeg: ffmpeg's zoompan at 4K was far too slow on this Mac (>5 min); this takes ~20 s.
- Because of those ~20 s, the preview is sent first and the Reel follows as a video; it is
  made once per round. Edits that trim the video are not built.
- Instagram Reel through resumable upload (bytes to rupload.facebook.com, no public URL
  needed), share_to_feed=false so the grid keeps only the carousel. A failed Reel doesn't
  block the post going live; the MP4 is sent for TikTok either way.
- Live check: P-0003's Reel uploaded and finished processing on Instagram; media_publish
  was deliberately not called, so nothing was posted.

**Outcome:** feat(marketing) reels commit.

## 2026-11-29 · Claude Code (claude-opus-5-5) — first real drop: sets, bottles, identify
**Prompt** (verbatim):
> need to open up list to include bottles, p-004 blocked but nonetheless
> still returning what is it, despite logo photo being clear, should be more intelligent than this , ideally after getting 3 photos should get all details, what vision model are we using, are we usign the search api, then consider sometimes will send a set of items

**Findings on P-0004** (Dr. Brown's bottles + Tommee Tippee warmer, sold as a set):
- The vision model answered with one JSON object per item; the parser took first "{" to
  last "}" and failed ("Extra data"), so the bot asked "what is it?".
- The line "1 bottle 700 All bottles 2500 Warmer 3000 Whole Set 5000 ..." made the price KES 1.
- The typed title gave brand "Dr", which matched 1,481 unrelated CPSC recalls; the
  search found an unrelated Amazon adapter.
- "bottle" was BLOCK.

**Decisions:**
- Identify: prompt asks for {"items": [...]} (one entry per distinct product, max 4);
  the parser accepts that, a flat object, or several objects with prose around them.
  All album photos (up to 6) go to the model, not 3.
- Sets: the screen sees every product's category; the recall check runs per product
  and the worst result wins; the lookup runs per branded product (facts labelled by
  product), with no single KE price reference for a set.
- Price lists: two or more "label price" pairs make a price list. The bot asks which
  is the headline price (never picks); the others go in the IG/FB caption as "Also
  sold separately: ...", and caption validation allows exactly those amounts. A first
  number under KES 100 is never a price.
- Brand from a typed name: a short first word joins the next ("Dr Brown's" -> "Dr.
  Brown"), and a trailing "'s" is dropped before the CPSC search.
- Bottles: moved from BLOCK to REVIEW on the operator's explicit request (removing a
  BLOCK term needs human approval; this entry and the PR record it). Teethers stay BLOCK.
- Live re-run on P-0004's photos: identified automatically ("Dr Brown's baby bottles
  (x4)", 0.95) but the free model did not list the warmer as a second product. A
  stronger vision model is a cost decision left to the operator.
- Live CPSC check: Tommee Tippee electric bottle/food warmers were recalled in 2016
  (CPSC 16199); the set will show "possible recall" for the operator to check.

**Outcome:** fix(marketing) commit. P-0004 stays BLOCKED (final state); re-drop it.

## 2026-11-29 · Claude Code (claude-opus-5-5) — free models, label photos, richer details
**Prompts** (verbatim):
> cant switch to a stronger vision model atm, need to use the best of what exists, could you list those under openrouter that are free and advise, should we require that user takes photo of the serial?
> yes we can do that and retest on a new post but the description is coming back abit thin - could we get more metadata on the item - e.g bottle size, material, that its anticolic etc - typically this is something we could get from. brave search or nemotron itself as well - remember these details matter to the buyer

**Decisions:**
- Free vision models bake-off on the real P-0004/P-0003 photos (through llm.py):
  nemotron-3.5-super-vl best (kept); nemotron-3-nano-omni a usable backup; both Gemma 4
  free models returned 429 every time; openrouter/free (random), particle-1 (coding) and
  lyria (music) unsuitable.
- Label photos, not for everything: recall-relevant categories (strollers, high chairs,
  carriers, bouncers, walkers, bassinets, playpens, monitors), anything electric, or a
  "possible" recall. An album captioned `label P-000N` is read for model number and
  date; the recall check then matches that exact model (a model number with digits makes
  the check exact: named in a recall = BLOCK, otherwise clear, never "possible").
- Missed set items: the model lists every brand it reads; a brand no product accounts
  for triggers "I also see X: part of this set?".
- Richer details, still grounded: the vision model copies features printed on the item or
  box (kept only when they appear in the text it read; brand/warnings filtered), shown as
  "(photo)"; the web lookup asks for up to 8 buyer-relevant facts per category (capacity,
  material, BPA free, anti-colic, teat level, weight limits...), searches without counts
  like "(x4)", and matches brands ignoring dots and "'s" ("Dr Brown's" = "Dr. Brown's",
  which had made the lookup find nothing). Captions carry up to 8 facts. The model's own
  memory is not used as a source (it can't be cited).
- Live re-run on P-0004: both products identified (bottles + Tommee Tippee warmer),
  "8 oz / 250 ml" read off the box, and 6 sourced web facts for the bottles (8 oz,
  Level 1 slow flow, 0m+, BPA-free, reduces colic, 4-pack). No facts for the warmer
  without its model number.

**Outcome:** feat(marketing) commit.

## 2026-11-29 · Claude Code (claude-opus-5-5) · studio graphics and layered Reel
**Prompt** (verbatim):
> replied 5000, and now actually posts to facebook and instagram, gives me back a reel to put on tiktok, do we know that approve packs the post to go on the schedule as it should , or how have we implemented the schedule, the graphics on top of the photo are okay but alittle bland, anyway to layer ontop of the pipeline something like canva, etc, and the video too, some effects , graphics etc with our current pipeline and could we also autopost to tiktok? ask me clarifying questions

Answers to clarifying questions: graphics = upgrade the current look in-house (operator reviews first); video = upgrade our own ffmpeg video; TikTok = upload to inbox as a draft; TikTok is a Business account with no developer account yet.

**Decisions:**
- Schedule checked in the DB: approve proposed P-0005 into the Thu 3 Dec 19:00 drop special; "Now" moved it (moved_from kept) and the 5-minute tick published it. No change needed.
- Canva Autofill needs Canva Enterprise; template SaaS (Placid/Bannerbear, Creatomate/Shotstack) rejected by the operator in favour of in-house.
- New "studio" template (template version 3) beside classic/bold, opt-in until the operator approves it as the default: full-bleed feed with scrims; story/TikTok show the whole photo on a card over a blurred copy (no cropping); logo, title, ticked fact chips, yellow price tag, CTA pill. Photos are never altered; price text is the admin's price. Title added to the creative checks.
- Reel: studio frames also render as layers (photo / fixed chrome / text). Photo zooms, chrome holds still, text slides up after each transition, shots push in from the right, and an end card closes the video. Classic stills still work as before.
- TikTok research (developers.tiktok.com): inbox upload needs the video.upload scope approved; HTTPS redirect URI; 2 h access tokens, rotating 180-day refresh tokens; at most 5 pending drafts per 24 h; content-sharing guidelines say no brand logo/watermark/promotional text on content shared via the API. Not built yet: needs the developer app and an operator decision on a TikTok-clean video variant.

**Outcome:** commit below; TikTok inbox integration left for the next step.

## 2026-11-29 · Claude Code (claude-opus-5-5) · TikTok inbox drafts
**Prompt** (verbatim):
> yes clean tiktok version, extras wait a day, github pages fine

**Decisions:**
- Clean TikTok video (`tiktok.mp4`): same layered frames with a chrome layer that keeps the code but drops the logo, and no end card. TikTok's content-sharing guidelines rule out logos/promotional text on API uploads; "DM to buy" stays in the caption. Without a TikTok login the same clean video is sent to Telegram to post by hand (the Reel is already on Instagram).
- `marketing/tiktok.py` is the only module that calls TikTok (guardrail test). Inbox upload only (scope video.upload); a test asserts the Direct Post endpoint and video.publish scope never appear.
- Tokens: 2 h access, 180-day rotating refresh, so they live in `data/cache/tiktok_token.json` (gitignored, mode 600), not .env. Login is a CLI step with an anti-CSRF state; the redirect is a static GitHub Pages page that only displays the URL (no scripts from elsewhere, no referrer).
- 5-a-day cap: each published listing gets a WAITING TikTok publication; every tick sends the oldest while fewer than 5 LIVE drafts in the past 24 h; the admin is told when extras will go. A failed upload sends the video for posting by hand.
- GitHub Pages from `/docs` (repo is public; `.nojekyll` so markdown isn't built). Site: home, TikTok callback, privacy, terms (contact via Instagram DM; no personal email published). Pages source must move to main after the PR merges.
- TIKTOK_DRAFTS_ENABLED defaults to false.

**Outcome:** commit below; next: the operator creates the TikTok developer app (their clicks), keys into .env, then `mkt tiktok-login`.

## 2026-11-29 · Claude Code (claude-opus-5-5) · studio as the default
**Prompt** (verbatim):
> make the studio template the default and create a parameter like xmas easter other holiday (perhaps even for this you can suggest) where we could add corresponding graphics for holiday/season offers, would respond to an offer/season parameter flag in the message  - put this in its own PR for later for now - could i have chrome run this creation of a developers account

**Decisions:**
- `Layout.template` defaults to "studio". Layouts are stored with their template, so listings already rendered keep classic; only new listings (no stored layout) get studio. Classic render tests now pin `template="classic"`.
- Seasonal themes go on their own branch/PR (`task/mkt-seasons`), left open for later.
- TikTok developer sign-up: Chrome opened to the sign-up page; the email, verification code, password and terms acceptance are the operator's.

**Outcome:** commit below.

## 2026-11-30 · Claude Code (claude-opus-5-5) · TikTok site verification
**Prompt** (verbatim):
> ok lets go on and proof we own the website
> go ahead and upload the logo you made
> we set up sandbox and record the demo
> then lets copy the keys

**Decisions:**
- TikTok's URL-prefix verification for https://ndethi.github.io/baby-arb-ke/site/ needs its signature file at that prefix. Added `docs/site/tiktok<token>.txt` exactly as downloaded (68 bytes, `tiktok-developers-site-verification=...`). It is a public verification string, not a secret.
- The developer app lives in the organization ending 8039; a duplicate empty organization (…5192) was created by a double click and is pending the operator's decision.
- App client key and secret are not copied by the agent: the operator pastes them into .env.

**Outcome:** commit below.
- Demo prep: added `baby-arb mkt tiktok-draft CODE` (tick.send_draft_now) to send one listing's clean video to the TikTok inbox on the admin's explicit command, so the review demo can show Login Kit + inbox upload without publishing to Facebook/Instagram. It works with TIKTOK_DRAFTS_ENABLED off (explicit command), counts toward and enforces the 5-a-day cap, and records the draft like queued ones.
- Sandbox "demo" created on the developer app (Login Kit + Content Posting API, same redirect, video.upload only); the operator logs in as the target user. The production draft can't be saved until the demo video is uploaded, so it is kept open in its tab.

## 2026-12-02 · Claude Code (claude-opus-5-5) · review fixes
**Prompt** (verbatim):
> write the PR review guides first and actually spin up a reviewer sub agent to approve them
> yes go ahead with the fixes on #8

**Decisions:**
- A reviewer sub-agent (isolated worktree, read-only, nothing posted) reviewed PRs #2 to #10; GitHub can't approve a PR from its own author's account, so verdicts went into `docs/review/PR_REVIEW_GUIDES.md`. Six should-fix findings were re-checked in the code and fixed here, on the stack's top branch, so `main` never holds them once the stack merges together.
- Open safety review: ⏩ Now and ⏭ Skip used to clear a REVIEW like ✅ Approve (checked). Now only a button that says "(checked)" clears it; with a review open the card shows "⏩ Now (checked)" / "⏭ Skip (checked)" (callbacks `nowc` / `skipc`). Rejected: refusing Now outright, which would leave no way to post a checked item now. CLI: `mkt approve --now --checked`, `cal skip --checked`.
- Telegram sends raise `TelegramSendError` with the method and Telegram's description only; httpx errors (which quote the URL holding the bot token) are never chained. Existing bot logs were checked: no token in them.
- Publishing: the permalink lookup after a post is created never raises (`_permalink`), so `_twice` only retries when nothing was published. Rejected: idempotency keys (Graph has none for these endpoints).
- `mkt publish` only posts APPROVED, SCHEDULED or LIVE listings.
- `#seller` name runs to a separator (`,;:|` or ` - `) or over the leading capitalised words, at most 4. When unsure, words go to the private name rather than the public notes; the admin sees and can fix the name on the seller card.
- Recall: two or more shared words of a multi-word model name is "possible" (REVIEW), so a model-family recall isn't "clear". One shared word never counts.

**Outcome:** six fix commits below, each with tests; review guide added. Left for later: the reviewer's nits (listed in the guide).

## 2026-12-03 · Claude Code (claude-opus-5-5) · scheduler crash path
**Prompt** (verbatim):
> fix the scheduler nit too then lets bring all to per before main merge to main before moving forward to the next feature

**Decisions:**
- `tick._publish` claims the slot (`reminded_at`) before publishing so a second tick never double-posts; that stays. The work after the claim moved to `_publish_claimed`, and any unexpected exception there (missing photo, no ffmpeg, a bug) now rolls back, sends the reminder with the files plus a warning naming the error type, and returns `publish error CODE`. Before, it ended the tick silently and the admin heard only 2 hours later as MISSED; it also skipped any other slot due in the same tick.
- The log line records the error type only, not the message.

**Outcome:** commit below.
