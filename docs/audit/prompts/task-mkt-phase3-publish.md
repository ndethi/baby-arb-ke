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
