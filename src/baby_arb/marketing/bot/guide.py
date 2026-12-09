"""/help as an interactive guide: a topic menu, step-by-step pages, and "what's waiting on me".

Pages are plain text with inline buttons (callback data 'h:<page>'), so an
admin can tap through them in Telegram: menu -> topic -> related topic. The
"todo" page reads the live listings and says, per item, what the admin can do
next. Nothing here changes data: every action is still the admin's own
command or button.

'/help <word>' jumps straight to a page ('/help sold', '/help tiktok').
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlmodel import Session, col, select

from baby_arb.marketing.bot.cards import HELP, Buttons, Text
from baby_arb.posting.tables import Listing, ScheduleRow

NAIROBI = ZoneInfo("Africa/Nairobi")
PREFIX = "h:"


@dataclass(frozen=True)
class Page:
    """One help page: a title, the steps, and where to go next."""

    title: str
    body: str
    related: tuple[str, ...] = ()
    words: tuple[str, ...] = ()  # what '/help <word>' matches


PAGES: dict[str, Page] = {
    "post": Page("📸 Post a new item", """1. Take 1-6 clear photos (the best one first).
2. Send them as ONE album, with the caption line on the album:
   2000 B 0-36m washed, small mark on strap
   = price · grade A/B/C · age range · notes
   Price first, always. Add 'buy 600' (what you paid) or 'ref 8500' (new price in Nairobi) if you know them.
3. The bot may ask what the item is, or for a label photo. Just reply.
4. It runs the safety checks (recalls, never-sell list), then sends a preview: graphics, captions and a proposed time.
5. Tap ✅ Approve. That books the slot. Nothing is posted before you approve.""",
                 ("preview", "schedule", "safety"), ("new", "photo", "photos", "album", "list")),
    "preview": Page("✏️ Fix a preview", """Tap ✏️ Edit (or reply to the preview) and say what to change in plain words, e.g.
 • price 1800 · grade A · title Graco FastAction stroller
 • price bigger · move price to top right · hide the details
 • use photo 3 as main · crop photo 2 to the top
 • drop 'washed' from the caption
 • use the panel template (default) / studio / classic
 • christmas look / no season (or add #xmas to the drop line when you send the photos)
 • no ai background / bring back the background (when AI scenes are on)
You get a new round to check. Repeat until it looks right, then ✅ Approve.
❌ Reject drops it (a reason helps the bot learn). 'show P-0007' resends a preview.""",
                    ("post", "schedule"), ("edit", "change", "fix", "reject", "show")),
    "schedule": Page("🗓 When posts go out", """✅ Approve books the next free slot from the calendar:
 drops Thu 19:00 · listings Tue/Fri 12:30 · no posts on Sunday.
At that time the bot posts to Facebook and Instagram and sends you the TikTok video.
 • ⏩ Now: post straight away instead ('Now (checked)' when a safety review is open).
 • 🕒 Move, or type 'move P-0007 fri 19:00'.
 • ⏭ Skip, or 'skip P-0007': keep it approved, no slot.
 • 'posted P-0007' if you posted it yourself.
/week shows this week's slots · /slots the calendar · /pause and /resume stop and restart posting.""",
                     ("post", "tiktok", "status"), ("slot", "slots", "time", "move", "now", "skip",
                                                    "calendar", "week", "pause")),
    "sold": Page("💰 Sold, collected, back", """When a buyer pays:
 • 'sold P-0007' (or tap 💰 Sold under the 'is live' message). Add a price or channel if it differs: 'sold P-0007 1800 jiji'.
   You get a SOLD graphic for a story and a button to mark the Facebook post SOLD.
   Instagram captions can't be edited by the bot: add 'SOLD' by hand.
When the buyer picks it up or it's delivered:
 • 'collected P-0007'
If the sale falls through:
 • 'back P-0007': the item is for sale again.
/stock lists what's live and what's sold but not collected yet.""",
                 ("status", "seller"), ("sell", "sale", "paid", "collected", "collect", "back",
                                        "stock")),
    "seller": Page("🤝 Seller listings", """Selling an item for a parent:
1. Album with the line: '#seller 4500 Mary Wanjiku, barely used'. You get an L-code.
   The name runs to the comma; it never appears on the post.
2. Record the seller's contact and consent:
   'seller L-0003 0712345678 yes' (WhatsApp, and yes = buyers may get the number).
3. Before it can be approved, record the listing fee:
   'fee L-0003 500 QAB12CD34E' (M-Pesa code).
4. 'seller L-0003' shows what to tell a buyer.
Seller details are deleted 30 days after the sale.""",
                   ("post", "sold"), ("sellers", "consignment", "fee", "parent")),
    "safety": Page("🛡 Safety checks and labels", """Every item is checked before it can be posted:
 • ⛔ Blocked: on the never-sell list, or matches a recall. It can never be approved.
 • ⚠️ Review: something to check (e.g. a car seat's age). The buttons then say '(checked)':
   ✅ Approve (checked), ⏩ Now (checked) or ⏭ Skip (checked) means you checked it.
For an exact recall check, send a photo of the label (model number / date) with the caption 'label P-0007'.""",
                   ("post", "preview"), ("recall", "recalls", "label", "blocked", "review",
                                         "check")),
    "tiktok": Page("🎬 Videos and TikTok", """When an item goes live the bot makes a video from its photos:
 • Instagram gets it as a Reel automatically.
 • TikTok: until TikTok drafts are switched on, the bot sends you the video to post yourself.
   When they're on, it lands in your TikTok inbox as a draft: open TikTok, add a sound, paste the TikTok caption, post.
 • TikTok takes 5 drafts a day; extras go the next day and the bot tells you when.""",
                   ("schedule", "post"), ("video", "reel", "reels", "videos", "draft")),
    "content": Page("💬 Teasers, tips, behind the scenes", """For posts that aren't an item for sale:
1. '/post teaser', '/post tip' or '/post behind'
2. Send the album with one line of text.
They use the teaser (Mon), tip (Wed) and behind-the-scenes (Sat) slots. No price, no safety check.""",
                    ("schedule",), ("teaser", "tip", "behind", "content")),
    "dms": Page("📨 Buyer DMs", """When a buyer DMs @babyreshopke or the Facebook Page, a card lands here within ~2 minutes:
who wrote, which item (if they mention a code like P-0005 or p5), and the last few messages.
 • The card suggests a reply: 💡 a ready answer (still there? price? sold?) or ✍️ a draft
   written from the listing. 🙋 means it needs you (haggling, a problem, "where?").
 • Tap 📤 Send to send the suggestion, or reply to the card with your own words to send those.
   Nothing goes to a buyer without your tap. Sending only works within 24 hours of their last message.
 • You can still answer in the Instagram or Facebook app; the card updates with your reply (🏪).
 • When the buyer writes again you get a fresh card; the old one points to it.
 • Tap ✅ Done when it's handled (↩️ Reopen undoes it). /inbox lists open threads.
 • A buyer asks to be deleted: /inbox forget <#> (the # is on the card).
Message text is wiped after 60 days. Until Meta approves the app, only DMs from people with a role on the app show up.""",
                ("sold", "status"), ("inbox", "dm", "dms", "messages", "forget", "buyer", "send", "reply")),
    "status": Page("📋 Where things stand", """ • Tap 'What's waiting on me?' below for your to-do list.
 • /stock: what's live, days since posting, sold but not collected.
 • /week: this week's slots.
 • /cancel: drop a question the bot is waiting on.
 • /ping: is the bot alive?
 • Add #test to a drop line to try things out; 'test P-0007' marks an item as a test.""",
                   ("sold", "schedule"), ("stock", "week", "test", "cancel", "ping")),
    "all": Page("📖 All commands", HELP, (), ("commands", "everything", "cheatsheet", "list all")),
}

MENU_ORDER = ("post", "preview", "schedule", "sold", "dms", "seller", "safety", "tiktok",
              "content", "status", "all")


def _button(key: str) -> tuple[str, str]:
    return PAGES[key].title, PREFIX + key


def menu() -> Text:
    """The start page: what do you want to do?"""
    rows: Buttons = [[("🧭 What's waiting on me?", PREFIX + "todo")]]
    keys = list(MENU_ORDER)
    rows += [[_button(a), _button(b)] for a, b in zip(keys[::2], keys[1::2], strict=False)]
    if len(keys) % 2:
        rows.append([_button(keys[-1])])
    return Text("babyReShop bot: what do you want to do?\n"
                "Tap a topic. '/help sold' (or any word) jumps straight there.", rows)


def page(key: str) -> Text:
    """One topic page with buttons to related topics and back to the menu."""
    p = PAGES[key]
    rows: Buttons = [[_button(k) for k in p.related[:2]]] if p.related else []
    if len(p.related) > 2:
        rows.append([_button(k) for k in p.related[2:4]])
    rows.append([("🧭 What's waiting on me?", PREFIX + "todo"), ("◀ Menu", PREFIX + "menu")])
    return Text(f"{p.title}\n\n{p.body}", rows)


def find_page(word: str) -> str | None:
    """Page for a '/help <word>' argument, or None."""
    w = word.strip().lower().lstrip("/")
    if not w:
        return None
    for key, p in PAGES.items():
        if w == key or w in p.words or w in p.title.lower():
            return key
    for key, p in PAGES.items():  # first word of a phrase: "/help sold items"
        if w.split()[0] in (key, *p.words):
            return key
    return None


# --------------------------------------------------------------------------- todo

def _when(at: datetime) -> str:
    return at.astimezone(NAIROBI).strftime("%a %d %b %H:%M")


def todo(session: Session, now: datetime, limit: int = 8) -> Text:
    """What's waiting on the admin, item by item, with the command for each."""
    rows = session.exec(select(Listing).where(col(Listing.status).in_(
        ["INTAKE", "PREVIEW", "EDITING", "APPROVED", "SOLD"])).order_by(
        col(Listing.created_at))).all()
    groups: dict[str, list[str]] = {
        "needs an answer": [], "to approve": [], "approved, no time yet": [],
        "sold, not collected": [],
    }
    for item in rows:
        name = f"{item.code}{' 🧪' if item.is_test else ''} {item.title or ''}".strip()
        if item.status == "INTAKE":
            groups["needs an answer"].append(f"{name}: reply to the bot's question about it "
                                             f"(or /cancel)")
        elif item.status in {"PREVIEW", "EDITING"}:
            groups["to approve"].append(f"{name}: 'show {item.code}', then ✅ Approve or ✏️ Edit")
        elif item.status == "APPROVED":
            groups["approved, no time yet"].append(f"{name}: 'move {item.code} fri 19:00'")
        elif item.status == "SOLD":
            groups["sold, not collected"].append(
                f"{name}: 'collected {item.code}' when picked up, 'back {item.code}' if it "
                f"fell through")
    missed = session.exec(select(ScheduleRow).where(ScheduleRow.status == "MISSED")).all()
    queued = session.exec(select(ScheduleRow).where(
        ScheduleRow.status == "QUEUED", col(ScheduleRow.slot_at) > now).order_by(
        col(ScheduleRow.slot_at))).all()

    lines = ["🧭 What's waiting on you"]
    for label, items in groups.items():
        if items:
            lines.append(f"\n{label.capitalize()} ({len(items)}):")
            lines += [f" • {i}" for i in items[:limit]]
            if len(items) > limit:
                lines.append(f" • … and {len(items) - limit} more")
    if missed:
        lines.append(f"\nMissed slots ({len(missed)}):")
        lines += [f" • {r.listing_code}: 'posted {r.listing_code}' if you posted it, or "
                  f"'move {r.listing_code} <when>'" for r in missed[:limit]]
    if len(lines) == 1:
        lines.append("\nNothing. 🎉 Send an album to list something new.")
    if queued:
        lines.append(f"\nComing up: {len(queued)} booked, next {queued[0].listing_code} "
                     f"{_when(queued[0].slot_at)}.")
    return Text("\n".join(lines), [[("📸 Post a new item", PREFIX + "post"),
                                    ("◀ Menu", PREFIX + "menu")]])


def answer(session: Session, now: datetime, data: str) -> Text | None:
    """The page for a help button ('h:<page>'), or None for anything else."""
    if not data.startswith(PREFIX):
        return None
    key = data[len(PREFIX):]
    if key == "menu":
        return menu()
    if key == "todo":
        return todo(session, now)
    return page(key) if key in PAGES else None
