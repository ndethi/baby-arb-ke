"""`baby-arb mkt ...` and `baby-arb bot ...` commands.

Every command works without Telegram so it can be run by hand, by tests and
by Hermes cron (no-agent jobs).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import date
from pathlib import Path
from typing import Annotated, Any, TypeVar

import typer
from rich.console import Console
from sqlmodel import Session

from baby_arb.config import get_settings
from baby_arb.storage.migrate import run_migrations

console = Console()

mkt_app = typer.Typer(help="Marketing engine commands (docs/marketing/ENGINE_SPEC.md).")
cal_app = typer.Typer(help="Content calendar (config/calendar.yaml).")
mkt_app.add_typer(cal_app, name="cal")
bd_app = typer.Typer(help="AI backdrop library (render/backdrops.py).")
mkt_app.add_typer(bd_app, name="backdrops")
bot_app = typer.Typer(help="Shop Telegram bot.")

T = TypeVar("T")
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}
# `mkt publish` only posts what an admin already approved (and that isn't sold yet).
PUBLISHABLE = frozenset({"APPROVED", "SCHEDULED", "LIVE"})


def _run(fn: Callable[[Any], T]) -> T:
    """Run a pipeline step as actor "cli"; FlowError exits with code 1."""
    from functools import partial

    from baby_arb.marketing import pipeline as pl
    from baby_arb.marketing.calendar import load_config
    from baby_arb.marketing.lookup import make_lookup
    from baby_arb.marketing.recall import make_recall
    from baby_arb.marketing.render.backdrops import backdrop_dir
    from baby_arb.marketing.render.static import render_listing
    from baby_arb.posting.tables import utcnow
    from baby_arb.storage.db import get_engine

    settings = get_settings()
    engine = get_engine(settings.database_url)
    with Session(engine) as session:
        ctx = pl.Context(
            session=session, cfg=load_config(), assets_dir=Path(settings.marketing_assets_dir),
            actor="cli", now=utcnow(),
            renderer=partial(render_listing, channel=settings.render_browser_channel,
                             backdrop_dir=backdrop_dir(settings)),
            lookup=make_lookup(settings.brave_search_api_key, engine,
                               settings.brave_daily_call_cap),
            recall=make_recall(),
        )
        try:
            return fn(ctx)
        except pl.FlowError as exc:
            console.print(f"[red]{exc}[/red]", emoji=False)
            raise typer.Exit(code=1) from exc


def _show(result: object) -> None:
    from baby_arb.marketing import pipeline as pl

    if isinstance(result, str):
        console.print(result, emoji=False)
    elif isinstance(result, pl.Need):
        console.print(f"[yellow]Needs {result.what}:[/yellow] {result.message}", emoji=False)
    elif isinstance(result, pl.Blocked):
        console.print(f"[red]BLOCKED {result.code}:[/red] {', '.join(result.reasons)}")
    elif isinstance(result, pl.Question):
        console.print(f"[yellow]{result.code}:[/yellow] {result.text}", emoji=False)
    elif isinstance(result, pl.Preview):
        console.print(f"[green]{result.code} round {result.round}[/green] · {result.slot_line}",
                      emoji=False)
        for line in result.echo:
            console.print(f"  applied: {line}", emoji=False)
        for line in result.info:
            console.print(f"  info: {line}", emoji=False)
        for line in result.warnings + result.issues:
            console.print(f"  [yellow]! {line}[/yellow]", emoji=False)
        for path in result.assets:
            console.print(f"  {path}")
        console.print(f"\nIG + FB:\n{result.caption_ig}\n\nTikTok:\n{result.caption_tiktok}",
                      emoji=False)


def _album(folder: Path) -> list[bytes]:
    files = sorted(p for p in folder.iterdir() if p.suffix.lower() in IMAGE_SUFFIXES)
    return [p.read_bytes() for p in files]


@mkt_app.command("intake")
def mkt_intake(
    album: Annotated[Path, typer.Option(exists=True, file_okay=False, help="Photo folder")],
    line: Annotated[str, typer.Option(help="Caption line, e.g. '2000 B 0-36m washed'")] = "",
    post: Annotated[str | None, typer.Option(help="Content post kind: teaser|tip|behind")] = None,
) -> None:
    """New listing from a folder of 1-6 photos and the caption line."""
    from baby_arb.marketing import pipeline as pl

    photos = _album(album)
    _show(_run(lambda ctx: pl.intake(ctx, photos, line, post)))


@mkt_app.command("answer")
def mkt_answer(
    code: str,
    what: Annotated[str, typer.Argument(help="price | title")],
    text: str,
) -> None:
    """Answer the bot's question for a listing in intake (price or title)."""
    from baby_arb.marketing import pipeline as pl

    _show(_run(lambda ctx: pl.answer(ctx, code, what, text)))


@mkt_app.command("override")
def mkt_override(code: str) -> None:
    """Admin override of a REVIEW safety verdict (never possible for BLOCK)."""
    from baby_arb.marketing import pipeline as pl

    _show(_run(lambda ctx: pl.override(ctx, code)))


@mkt_app.command("test")
def mkt_test(code: str) -> None:
    """Flag a listing as a test drop (closed unless already live)."""
    from baby_arb.marketing import pipeline as pl

    _show(_run(lambda ctx: pl.mark_test(ctx, code)))


@mkt_app.command("publish")
def mkt_publish(
    code: str,
    allow_test: Annotated[bool, typer.Option(help="Also publish a test listing")] = False,
    with_reel: Annotated[bool, typer.Option("--reel/--no-reel",
                                            help="Also publish the Instagram Reel")] = True,
) -> None:
    """Publish a rendered listing to Instagram and the Page right now (outside the calendar).

    For checks and one-offs: it does not change the listing's status. In normal use
    approve with ⏩ Now and let the calendar tick publish.
    """
    from baby_arb.marketing import pipeline as pl
    from baby_arb.marketing.publish import make_meta, publish_listing

    meta = make_meta(get_settings())
    if meta is None:
        console.print("Publishing is off: set META_PUBLISH_ENABLED=true and the META_* values.")
        raise typer.Exit(code=1)

    def go(ctx: Any) -> str:
        listing = pl.get_listing(ctx.session, code)
        if listing.is_test and not allow_test:
            raise pl.FlowError(f"{listing.code} is a test listing; add --allow-test.")
        if listing.status not in PUBLISHABLE:
            raise pl.FlowError(f"{listing.code} is {listing.status}; only an approved, "
                               "scheduled or live listing can be published. Approve it first.")
        reel = pl.make_reel(ctx, listing.code) if with_reel else None
        result = publish_listing(ctx.session, meta, listing, None,
                                 ctx.assets_dir / "ready" / listing.code / "publish", reel=reel)
        lines = [f"{p.platform}: {p.url or p.post_id}" for p in result.live]
        lines += [f"{k} FAILED: {v}" for k, v in result.failed.items()]
        return "\n".join(lines) or "Already published."

    _show(_run(go))


@mkt_app.command("unpublish")
def mkt_unpublish(code: str) -> None:
    """Delete a listing's live posts (Page post and Instagram media) and mark them DELETED."""
    from sqlmodel import select

    from baby_arb.marketing import pipeline as pl
    from baby_arb.marketing.publish import MetaError, make_meta
    from baby_arb.posting.tables import Publication

    meta = make_meta(get_settings())
    if meta is None:
        console.print("Publishing is off: set META_PUBLISH_ENABLED=true and the META_* values.")
        raise typer.Exit(code=1)

    def go(ctx: Any) -> str:
        listing = pl.get_listing(ctx.session, code)
        lines = []
        for pub in ctx.session.exec(select(Publication).where(
                Publication.listing_code == listing.code, Publication.status == "LIVE")).all():
            try:
                meta.delete(pub.post_id or "", pub.platform)
                pub.status = "DELETED"
                lines.append(f"{pub.platform}: deleted {pub.post_id}")
            except MetaError as exc:
                lines.append(f"{pub.platform}: not deleted ({exc}); delete {pub.url} by hand")
            ctx.session.add(pub)
        ctx.session.commit()
        return "\n".join(lines) or "Nothing live."

    _show(_run(go))


@mkt_app.command("sold")
def mkt_sold(code: str, args: Annotated[list[str] | None, typer.Argument(
        help="Optional price and channel, e.g. 1800 whatsapp")] = None) -> None:
    """Mark a listing sold (records the sale and makes the SOLD graphic)."""
    from baby_arb.marketing import inventory as inv

    reply = _run(lambda ctx: inv.sold(ctx, code, " ".join(args or [])))
    _show(reply.text + (f"\nSOLD graphic: {reply.image}" if reply.image else ""))


@mkt_app.command("seller")
def mkt_seller(code: str, args: Annotated[list[str] | None, typer.Argument(
        help="Optional name, phone and yes/no, e.g. 0712345678 yes")] = None) -> None:
    """Set or show a seller listing's seller (WhatsApp and consent to share it)."""
    from baby_arb.marketing import sellers

    _show(_run(lambda ctx: sellers.seller_command(ctx, code, " ".join(args or []))))


@mkt_app.command("fee")
def mkt_fee(code: str, amount: str, mpesa_ref: str) -> None:
    """Record our fee for a seller listing and its M-Pesa code."""
    from baby_arb.marketing import sellers

    _show(_run(lambda ctx: sellers.fee_command(ctx, code, f"{amount} {mpesa_ref}")))


@mkt_app.command("collected")
def mkt_collected(code: str) -> None:
    """The buyer has the item: close the sale."""
    from baby_arb.marketing import inventory as inv

    _show(_run(lambda ctx: inv.collected(ctx, code)))


@mkt_app.command("back")
def mkt_back(code: str) -> None:
    """The sale fell through: back on sale (Facebook caption restored)."""
    from baby_arb.marketing import inventory as inv
    from baby_arb.marketing.publish import make_meta

    meta = make_meta(get_settings())
    _show(_run(lambda ctx: inv.back(ctx, code, meta)))


@mkt_app.command("stock")
def mkt_stock() -> None:
    """Live listings with days since posting, and sold awaiting collection."""
    from baby_arb.marketing import inventory as inv
    from baby_arb.posting.tables import utcnow
    from baby_arb.storage.db import get_engine

    with Session(get_engine(get_settings().database_url)) as session:
        console.print(inv.stock(session, utcnow()), emoji=False)


@mkt_app.command("reel")
def mkt_reel(code: str) -> None:
    """Make (or find) the Reel MP4 for a listing's latest round."""
    from baby_arb.marketing import pipeline as pl

    _show(str(_run(lambda ctx: pl.make_reel(ctx, code))))


@mkt_app.command("tiktok-video")
def mkt_tiktok_video(code: str) -> None:
    """Make (or find) the clean TikTok video (no logo, no end card) for a listing."""
    from baby_arb.marketing import pipeline as pl

    _show(str(_run(lambda ctx: pl.tiktok_video_for(ctx.session, pl.get_listing(ctx.session, code),
                                                   ctx.assets_dir))))


@mkt_app.command("tiktok-login")
def mkt_tiktok_login(
    url: str = typer.Option(None, "--url", help="The address the TikTok callback page shows."),
) -> None:
    """Log in to TikTok: without --url prints the login link; with it, saves the token."""
    from baby_arb.marketing.tiktok import TikTokClient, TikTokError, TokenStore

    settings = get_settings()
    if not (settings.tiktok_client_key and settings.tiktok_client_secret):
        console.print("[red]TIKTOK_CLIENT_KEY / TIKTOK_CLIENT_SECRET are not set in .env[/red]")
        raise typer.Exit(code=1)
    client = TikTokClient(settings.tiktok_client_key, settings.tiktok_client_secret,
                          settings.tiktok_redirect_uri, TokenStore(Path(settings.tiktok_token_file)))
    if not url:
        console.print("Open this link, log in as @babyreshopke and allow access:\n")
        console.print(client.start_login(), soft_wrap=True)
        console.print("\nThen run: baby-arb mkt tiktok-login --url '<the address the page shows>'")
        return
    try:
        token = client.finish_login(url)
    except TikTokError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from None
    console.print(f"Logged in to TikTok (scopes: {token.get('scope')}). "
                  f"Token saved to {settings.tiktok_token_file}.")


@mkt_app.command("tiktok-draft")
def mkt_tiktok_draft(code: str) -> None:
    """Send one listing's clean video to your TikTok inbox as a draft now (needs tiktok-login).

    Works even while TIKTOK_DRAFTS_ENABLED is off (it's your explicit command), and
    counts toward TikTok's 5 drafts a day. Nothing is posted publicly.
    """
    from baby_arb.marketing.tick import send_draft_now
    from baby_arb.marketing.tiktok import TikTokClient, TikTokError, TokenStore
    from baby_arb.posting.tables import utcnow
    from baby_arb.storage.db import get_engine

    settings = get_settings()
    if not (settings.tiktok_client_key and settings.tiktok_client_secret):
        console.print("[red]TIKTOK_CLIENT_KEY / TIKTOK_CLIENT_SECRET are not set in .env[/red]")
        raise typer.Exit(code=1)
    client = TikTokClient(settings.tiktok_client_key, settings.tiktok_client_secret,
                          settings.tiktok_redirect_uri, TokenStore(Path(settings.tiktok_token_file)))
    with Session(get_engine(settings.database_url)) as session:
        try:
            publish_id = send_draft_now(session, code, client,
                                        Path(settings.marketing_assets_dir), utcnow())
        except TikTokError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(code=1) from None
    console.print(f"📥 {code.upper()}: sent to your TikTok inbox (publish id {publish_id}). "
                  "Open TikTok's notification to finish the post.", emoji=False)
    try:
        console.print(f"TikTok status: {client.status(publish_id)}")
    except TikTokError as exc:
        console.print(f"[yellow]status check failed: {exc}[/yellow]")


@mkt_app.command("render")
def mkt_render(code: str) -> None:
    """Render the next round of a listing in preview."""
    from baby_arb.marketing import pipeline as pl

    def go(ctx: Any) -> object:
        listing = pl.get_listing(ctx.session, code)
        if listing.status != "PREVIEW":
            raise pl.FlowError(f"{listing.code} is {listing.status}; render needs PREVIEW.")
        return pl.render_round(ctx, listing)

    _show(_run(go))


@mkt_app.command("edit")
def mkt_edit(code: str, text: Annotated[str, typer.Option(help="The admin's words")]) -> None:
    """Apply plain-words edits and re-render."""
    from baby_arb.marketing import pipeline as pl

    _show(_run(lambda ctx: pl.edit(ctx, code, text)))


@mkt_app.command("approve")
def mkt_approve(
    code: str,
    at: Annotated[str | None, typer.Option(help="Move first, e.g. 'fri 19:00'")] = None,
    now: Annotated[bool, typer.Option(help="Queue for immediate posting")] = False,
    checked: Annotated[bool, typer.Option(
        help="With --now: you checked the open safety review")] = False,
) -> None:
    """Approve a preview into its slot (or --at a time, or --now).

    Approving into a slot counts as checking an open safety review; --now needs --checked.
    """
    from baby_arb.marketing import pipeline as pl

    def go(ctx: Any) -> str:
        moved = pl.move(ctx, code, at) + "\n" if at else ""
        return moved + pl.approve(ctx, code, now=now, checked=checked or not now)

    _show(_run(go))


@mkt_app.command("reject")
def mkt_reject(code: str, reason: Annotated[str | None, typer.Option()] = None) -> None:
    """Reject a listing (the reason is logged as drift)."""
    from baby_arb.marketing import pipeline as pl

    _show(_run(lambda ctx: pl.reject(ctx, code, reason)))


@cal_app.command("next")
def cal_next(kind: str) -> None:
    """Show the next free slot of a kind."""
    from baby_arb.marketing.calendar import format_slot_line, load_config, next_free_slot
    from baby_arb.posting.tables import utcnow
    from baby_arb.storage.db import get_engine

    cfg = load_config()
    with Session(get_engine(get_settings().database_url)) as session:
        slot = next_free_slot(session, cfg, kind, utcnow())
    console.print(format_slot_line(slot) if slot else f"No free {kind} slot in "
                  f"{cfg.lookahead_days} days.", emoji=False)


@cal_app.command("week")
def cal_week(
    start: Annotated[str | None, typer.Option(help="Any date in the week, YYYY-MM-DD")] = None,
) -> None:
    """This week's slots: filled, empty, capacity."""
    from baby_arb.marketing.calendar import format_week, load_config, week_view
    from baby_arb.posting.tables import utcnow
    from baby_arb.storage.db import get_engine

    cfg = load_config()
    day = date.fromisoformat(start) if start else utcnow().astimezone(cfg.tz).date()
    with Session(get_engine(get_settings().database_url)) as session:
        console.print(format_week(week_view(session, cfg, day)), emoji=False)


@cal_app.command("assign")
def cal_assign(code: str, at: Annotated[str, typer.Option(help="e.g. 'fri 19:00'")]) -> None:
    """Give a listing a slot at a time (same as move)."""
    from baby_arb.marketing import pipeline as pl

    _show(_run(lambda ctx: pl.move(ctx, code, at)))


@cal_app.command("move")
def cal_move(code: str, when: str) -> None:
    """Move a listing's slot, e.g. `cal move P-0007 "fri 19:00"`."""
    from baby_arb.marketing import pipeline as pl

    _show(_run(lambda ctx: pl.move(ctx, code, when)))


@cal_app.command("skip")
def cal_skip(
    code: str,
    checked: Annotated[bool, typer.Option(
        help="From a preview: you checked the open safety review")] = False,
) -> None:
    """Take a listing off the calendar; it stays APPROVED."""
    from baby_arb.marketing import pipeline as pl

    _show(_run(lambda ctx: pl.skip(ctx, code, checked=checked)))


@cal_app.command("posted")
def cal_posted(code: str) -> None:
    """Mark a hand-posted listing as posted (LIVE)."""
    from baby_arb.marketing import pipeline as pl

    _show(_run(lambda ctx: pl.posted(ctx, code)))


class PrintNotifier:
    """--dry-run: print what tick would send."""

    def send_message(self, chat_id: int, text: str, reply_markup: Any = None) -> dict[str, Any]:
        """Print a message."""
        console.print(f"[dim]→ {chat_id}[/dim] {text}", emoji=False)
        return {}

    def send_media_group(
        self, chat_id: int, paths: Sequence[Path], caption: str | None = None
    ) -> list[dict[str, Any]]:
        """Print an album."""
        console.print(f"[dim]→ {chat_id}[/dim] album: {', '.join(p.name for p in paths)}")
        return []

    def send_video(self, chat_id: int, path: Path, caption: str | None = None) -> dict[str, Any]:
        """Print a video."""
        console.print(f"[dim]→ {chat_id}[/dim] video: {path.name}")
        return {}


@cal_app.command("tick")
def cal_tick(
    dry_run: Annotated[bool, typer.Option(help="Print instead of sending")] = False,
) -> None:
    """Reminders, MISSED and scheduled messages. Idempotent; silent when idle."""
    from baby_arb.marketing.bot.auth import Access
    from baby_arb.marketing.bot.send import OpsSender
    from baby_arb.marketing.calendar import load_config
    from baby_arb.marketing.tick import Notifier, tick
    from baby_arb.posting.tables import utcnow
    from baby_arb.storage.db import get_engine

    settings = get_settings()
    if settings.telegram_ops_chat_id is None:
        console.print("[red]TELEGRAM_OPS_CHAT_ID is not set[/red]")
        raise typer.Exit(code=1)
    notifier: Notifier
    if dry_run:
        notifier = PrintNotifier()
    else:
        if not settings.telegram_bot_token:
            console.print("[red]TELEGRAM_BOT_TOKEN is not set[/red]")
            raise typer.Exit(code=1)
        notifier = OpsSender(settings.telegram_bot_token, Access.from_settings(settings))
    from baby_arb.marketing.publish import make_meta
    from baby_arb.marketing.tiktok import make_tiktok

    meta = None if dry_run else make_meta(settings)
    tiktok = None if dry_run else make_tiktok(settings)
    with Session(get_engine(settings.database_url)) as session:
        done = tick(session, load_config(), notifier, settings.telegram_ops_chat_id, utcnow(),
                    meta=meta, assets_dir=Path(settings.marketing_assets_dir),
                    reels=not dry_run, tiktok=tiktok)
    for line in done:  # empty output when nothing happened (Hermes no_agent stays silent)
        console.print(line)


@bot_app.command("run")
def bot_run(
    tick_loop: Annotated[bool, typer.Option("--tick/--no-tick",
                                            help="Run cal tick every 5 min")] = True,
) -> None:
    """Run the shop bot (long polling). Answers allow-listed admins only."""
    from telegram import Update

    from baby_arb.marketing.bot.app import BotNotConfiguredError, build_application

    try:
        app = build_application(get_settings(), tick_enabled=tick_loop)
    except BotNotConfiguredError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    console.print("[green]babyReShop bot running. Ctrl-C to stop.[/green]")
    # Ask for every update type: Telegram keeps the last allowed_updates filter, and an
    # earlier messages-only getUpdates call had silently turned off button presses.
    app.run_polling(allowed_updates=Update.ALL_TYPES)


@mkt_app.command("llm-check")
def llm_check() -> None:
    """Send one tiny prompt through llm.py to confirm keys and the cap work."""
    from baby_arb.marketing.llm import complete

    result = complete(
        "llm_check",
        [{"role": "user", "content": "Reply with the single word: ready"}],
        max_tokens=10,
    )
    if result.degraded:
        console.print(f"[yellow]Degraded: {result.reason}[/yellow]")
        raise typer.Exit(code=1)
    console.print(f"[green]{result.provider} / {result.model}:[/green] {result.text}", emoji=False)


@bd_app.command("make")
def backdrops_make(
    look: Annotated[str, typer.Option(help="everyday or a season (xmas, easter, ...)")] = "everyday",
    aspect: Annotated[str, typer.Option(help="4:5 (feed) or 9:16 (story, TikTok)")] = "both",
    count: Annotated[int, typer.Option(help="Scenes per aspect (1-6)")] = 2,
) -> None:
    """Generate empty backdrop scenes with the Gemini image model (counts against the cap).

    The scenes never show the item; look at them with `mkt backdrops list` and
    delete any you don't like before switching BACKDROPS_ENABLED on.
    """
    from baby_arb.marketing.llm import generate_image
    from baby_arb.marketing.render import backdrops as bd
    from baby_arb.marketing.render import seasons

    settings = get_settings()
    look = look if look == bd.EVERYDAY else (seasons.find(look) or look)
    aspects = ["4:5", "9:16"] if aspect == "both" else [aspect]
    failed = False
    for a in aspects:
        try:
            res = bd.make(Path(settings.backdrops_dir), look, a, count,
                          lambda prompt, ratio: generate_image("backdrop", prompt,
                                                               aspect_ratio=ratio))
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(code=1) from None
        for path in res.written:
            console.print(f"[green]wrote[/green] {path}")
        for err in res.errors:
            console.print(f"[yellow]{look} {a}: {err}[/yellow]")
            failed = True
    if failed:
        raise typer.Exit(code=1)


@bd_app.command("list")
def backdrops_list() -> None:
    """Show the scenes in the library, per look and aspect."""
    from baby_arb.marketing.render import backdrops as bd

    settings = get_settings()
    root = Path(settings.backdrops_dir)
    state = "on" if settings.backdrops_enabled else "off (BACKDROPS_ENABLED=false)"
    console.print(f"Library {root}, used in renders: {state}")
    for look in bd.LOOKS:
        for a in ("4:5", "9:16"):
            for path in bd.library(root, look, a):
                console.print(f"  {look:<15} {a:<5} {path}")


def db_upgrade(
    url: Annotated[str | None, typer.Option(help="Database URL (default: DATABASE_URL)")] = None,
) -> None:
    """Create or migrate the database to the latest schema."""
    target = url or get_settings().database_url
    if target.startswith("sqlite:///"):
        Path(target.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
    run_migrations(url)
    console.print(f"[green]Database at head:[/green] {target}")
