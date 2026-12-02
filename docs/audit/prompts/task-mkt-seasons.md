# Prompt log: task/mkt-seasons

## 2026-11-29 · Claude Code (claude-opus-5-5) · seasonal looks
**Prompt** (verbatim):
> make the studio template the default and create a parameter like xmas easter other holiday (perhaps even for this you can suggest) where we could add corresponding graphics for holiday/season offers, would respond to an offer/season parameter flag in the message  - put this in its own PR for later for now - could i have chrome run this creation of a developers account

**Decisions:**
- Studio-as-default shipped on task/mkt-phase3-publish; this branch (stacked on it) holds only the seasonal looks, as its own PR to merge later.
- Ten seasons, chosen for Nairobi parents: xmas, new_year, easter, mothers_day, fathers_day, back_to_school (Kenyan term openings Jan/Apr-May/Aug-Sep), black_friday, eid, kenya (Madaraka, Mashujaa, Jamhuri) and a generic offer. Diwali, Valentine's and Children's Day were considered and left out (weak fit for baby gear); adding one is one Theme entry.
- One flag, two ways in: a tag in the drop line (`2500 B 0-6m #xmas`, removed before the line is parsed) or an edit (`christmas look`, `easter theme`, `no season`). Stored in `Layout.season`; template version 4.
- Graphics are in-house (CSS + inline SVG in the studio template): theme colours for the price tag, call-to-action pill and accent, a ribbon under the header, and edge decorations (snowflakes, baubles, eggs, hearts, pencils, crescents, confetti...) placed deterministically and kept off the wordmark, code and ribbon. Photos are never altered. Classic template ignores seasons; an edit asks to switch to studio first.
- Price rule: a season never touches the price. Badges and caption lines carry no numbers, percentages or discount words (tested); "christmas offer" means the Christmas look. The model prompt says so.
- TikTok: the ribbon is promotional text, so the clean TikTok chrome hides it (as it does the logo); decorations stay.
- Captions: one season line after the first line plus the season hashtag; when tags are full a house tag (never #babyreshopke) makes way, so IG 5 or fewer and TikTok 3-5 still hold.
- Preview hints: when a season's window includes today (Nairobi), the preview suggests "reply '<season> look'". Windows are approximate and only prompt the admin; Eid has no window (lunar) and is tag-only.
- Contrast: tag colours keep dark price text, CTA colours keep white text (luminance test); the ribbon picks its ink by luminance. The generic offer CTA was deepened to pass.

**Outcome:** commit below; PR left open for the operator to merge later.

## 2026-12-03 · Claude Code (claude-opus-5-5) · bring up to date with #8
**Prompt** (verbatim):
> fix the scheduler nit too then lets bring all to per before main merge to main before moving forward to the next feature

**Decisions:**
- Merged `task/mkt-phase3-publish` (review fixes and the scheduler fix) with a merge commit; no conflicts.
- The reviewer's nits on this PR (single-word edits like "sale" or "dad" switching a season on; the "offer" theme's wording) are not fixed here; the PR stays held.

**Outcome:** merge commit and this log entry.
