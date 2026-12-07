"""Inbox bridge (ENGINE_SPEC Phase 5): buyer DMs shown in the ops group.

Polling (5a) only reads. Suggestions (5b, `tiers`, `drafts`) are shown on the card;
`send.py` is the only code that messages a buyer, and only on an admin's tap.
"""
