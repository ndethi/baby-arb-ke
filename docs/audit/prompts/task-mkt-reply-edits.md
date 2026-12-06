# Prompt log: task/mkt-reply-edits

## 2026-12-05 · Claude Code (claude-opus-5-5)
**Prompt** (verbatim):
> ok if nothing failing and core functionality is on the right branch with can move on with dev, if i have access to a plus subsription on google though and can get google studio working can i get nano banana to do the poster creation instead - just thinking, graphics still looking a bit bland can open a new pr on this and then two responding with christmas look as shows on the preview does not resuslt in christmas graphic being created should i put that in the first caption next to image upload?

**Decisions:**
- Cause: the preview hint said "reply 'christmas look'", but plain text is only read as an
  edit after tapping ✏️ Edit; otherwise it is ignored silently (no edit_events rows at all
  in the live DB confirmed the text never reached the parser).
- Fix: a Telegram reply to a bot message that names a listing code is an edit of that
  listing, when nothing else is pending for that admin. Plain chat without a reply stays
  ignored, so two admins talking in the group don't trigger edits. A reply to a human's
  message is never an edit.
- Hints now say "reply to this message (or tap ✏️ Edit)" and mention the drop-line tag
  (`#xmas`), which already worked at upload.
- Nano Banana (Gemini image) is answered in chat and left for its own PR after Watson decides.

**Outcome:** handler change, hint and guide text, one bot test. Not pushed.
