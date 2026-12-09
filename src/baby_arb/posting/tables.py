"""SQLModel tables for the listing store (ENGINE_SPEC section 7).

Only the tables a phase uses are created by that phase's migration
(`migrations/versions/`). Columns that later phases fill are nullable now so
those phases add behaviour, not schema churn.

Prices are whole Kenyan shillings (int). The admin's price is stored as given.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import Column, DateTime, Numeric, UniqueConstraint
from sqlalchemy.engine import Dialect
from sqlalchemy.types import TypeDecorator
from sqlmodel import Field, SQLModel


def utcnow() -> datetime:
    """Timezone-aware current UTC time (column default)."""
    return datetime.now(UTC)


class UTCDateTime(TypeDecorator[datetime]):
    """DateTime stored as naive UTC and read back aware (SQLite drops tzinfo).

    Aware values in any zone are converted to UTC before they are written or
    compared, so a Nairobi time and its UTC equivalent match in queries.
    """

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Dialect) -> datetime | None:
        """Convert to naive UTC."""
        if value is None:
            return None
        if not isinstance(value, datetime):
            raise TypeError(f"expected datetime, got {type(value).__name__}")
        moment: datetime = value
        if moment.tzinfo is not None:
            moment = moment.astimezone(UTC)
        return moment.replace(tzinfo=None)

    def process_result_value(self, value: Any, dialect: Dialect) -> datetime | None:
        """Attach UTC."""
        if value is None:
            return None
        if not isinstance(value, datetime):
            raise TypeError(f"expected datetime, got {type(value).__name__}")
        moment: datetime = value
        return moment.replace(tzinfo=UTC)


def as_utc(value: datetime) -> datetime:
    """Read a stored time back as aware UTC (SQLite drops tzinfo)."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class Listing(SQLModel, table=True):
    """One item (P-code), seller listing (L-code) or content post (C-code)."""

    __tablename__ = "listings"

    code: str = Field(primary_key=True, max_length=16)
    kind: str = Field(max_length=16)  # own | seller | content
    status: str = Field(max_length=16, index=True)
    title: str | None = None
    brand: str | None = None
    model: str | None = None
    model_source: str | None = Field(default=None, max_length=8)  # auto | admin
    model_confidence: Decimal | None = Field(
        default=None, sa_column=Column(Numeric(4, 3), nullable=True)
    )
    category: str | None = None
    age_range: str | None = None
    grade: str | None = Field(default=None, max_length=1)  # A | B | C
    condition_note: str | None = None
    buy_price: int | None = None
    price: int | None = None
    price_source: str | None = Field(default=None, max_length=8)  # admin only
    ref_new_price: int | None = None
    seller_id: int | None = None  # FK added with the sellers table (Phase 3)
    template_version: int | None = None
    # Phase 1: render state and current captions (the latest round wins).
    layout: str | None = None  # JSON, see marketing/render/layout.py
    caption_ig: str | None = None
    caption_tiktok: str | None = None
    round: int = 0  # render round shown in the latest preview
    created_by: str | None = None  # admin Telegram ID or "cli"
    is_test: bool = False  # test drops: never real stock, left out of reports
    details: str | None = None  # JSON: model guess, looked-up facts and KE price ref
    created_at: datetime = Field(default_factory=utcnow)
    live_at: datetime | None = None
    sold_at: datetime | None = None


class Photo(SQLModel, table=True):
    """One photo of a listing, numbered from 1 in the order received."""

    __tablename__ = "photos"
    __table_args__ = (UniqueConstraint("listing_code", "n"),)

    id: int | None = Field(default=None, primary_key=True)
    listing_code: str = Field(foreign_key="listings.code", index=True)
    n: int
    path: str
    hash: str = Field(max_length=64)
    is_hero: bool = False


class ListingEvent(SQLModel, table=True):
    """Audit row for every listing and schedule status change."""

    __tablename__ = "listing_events"

    id: int | None = Field(default=None, primary_key=True)
    listing_code: str = Field(foreign_key="listings.code", index=True)
    from_status: str | None = None
    to_status: str
    actor: str  # Telegram admin ID or "system"
    note: str | None = None
    at: datetime = Field(default_factory=utcnow)


class SafetyVerdictRow(SQLModel, table=True):
    """Safety screen result for a listing; override_by is set by an admin."""

    __tablename__ = "safety_verdicts"

    id: int | None = Field(default=None, primary_key=True)
    listing_code: str = Field(foreign_key="listings.code", index=True)
    verdict: str = Field(max_length=8)  # PASS | REVIEW | BLOCK
    reasons: str  # JSON list
    recall_source: str  # e.g. "not_checked" until Phase 2
    override_by: str | None = None
    at: datetime = Field(default_factory=utcnow)


class LlmCall(SQLModel, table=True):
    """Every model call, including capped and failed ones."""

    __tablename__ = "llm_calls"

    id: int | None = Field(default=None, primary_key=True)
    purpose: str
    provider: str
    model: str
    status: str = Field(max_length=8)  # ok | error | capped
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: Decimal = Field(
        default=Decimal("0"), sa_column=Column(Numeric(10, 6), nullable=False)
    )
    error: str | None = None
    at: datetime = Field(default_factory=utcnow, index=True)


class CodeCounter(SQLModel, table=True):
    """Last number issued per code prefix (P, L, C)."""

    __tablename__ = "code_counters"

    prefix: str = Field(primary_key=True, max_length=1)
    last: int = 0


class BotState(SQLModel, table=True):
    """Small key/value flags such as `paused`."""

    __tablename__ = "bot_state"

    key: str = Field(primary_key=True)
    value: str
    updated_at: datetime = Field(default_factory=utcnow)


class ScheduleRow(SQLModel, table=True):
    """A calendar slot for a listing or content post (ENGINE_SPEC section 4).

    Status: PROPOSED -> QUEUED -> POSTED; QUEUED -> MISSED -> QUEUED | SKIPPED;
    PROPOSED | QUEUED -> SKIPPED.
    """

    __tablename__ = "schedule"

    id: int | None = Field(default=None, primary_key=True)
    listing_code: str = Field(foreign_key="listings.code", index=True)
    kind: str = Field(max_length=16)  # drop | listing | teaser | tip | behind
    slot_at: datetime = Field(sa_type=UTCDateTime, index=True)
    channels: str  # comma-separated, e.g. "instagram,facebook,tiktok"
    status: str = Field(max_length=10, index=True)
    proposed_by: str = Field(max_length=8)  # system | admin
    moved_from: datetime | None = Field(default=None, sa_type=UTCDateTime)
    reminded_at: datetime | None = Field(default=None, sa_type=UTCDateTime)
    posted_at: datetime | None = Field(default=None, sa_type=UTCDateTime)
    created_at: datetime = Field(default_factory=utcnow, sa_type=UTCDateTime)


class Render(SQLModel, table=True):
    """One rendered asset for one round of a listing's preview."""

    __tablename__ = "renders"

    id: int | None = Field(default=None, primary_key=True)
    listing_code: str = Field(foreign_key="listings.code", index=True)
    round: int
    asset: str  # feed | story | tiktok_<n> | reel | sold
    path: str
    template_version: int
    at: datetime = Field(default_factory=utcnow)


class EditEvent(SQLModel, table=True):
    """The drift log: one row per applied edit operation (or reject)."""

    __tablename__ = "edit_events"

    id: int | None = Field(default=None, primary_key=True)
    listing_code: str = Field(foreign_key="listings.code", index=True)
    round: int
    raw_text: str
    op: str
    target: str | None = None
    before: str | None = None
    after: str | None = None
    parsed_by: str = Field(max_length=8)  # rules | model | admin
    at: datetime = Field(default_factory=utcnow)


class Publication(SQLModel, table=True):
    """One post on one platform (ENGINE_SPEC section 7, Phase 3)."""

    __tablename__ = "publications"

    id: int | None = Field(default=None, primary_key=True)
    listing_code: str = Field(foreign_key="listings.code", index=True)
    schedule_id: int | None = Field(default=None, foreign_key="schedule.id")
    platform: str = Field(max_length=16)  # instagram | facebook | tiktok
    kind: str = Field(max_length=16)  # feed | story | reel | draft (TikTok inbox)
    post_id: str | None = None
    url: str | None = None
    status: str = Field(max_length=10)  # LIVE | FAILED | DELETED | WAITING (TikTok cap)
    error: str | None = None
    published_at: datetime = Field(default_factory=utcnow, sa_type=UTCDateTime)


class Sale(SQLModel, table=True):
    """One sale of a listing (ENGINE_SPEC section 7). No buyer details are stored."""

    __tablename__ = "sales"

    id: int | None = Field(default=None, primary_key=True)
    listing_code: str = Field(foreign_key="listings.code", index=True)
    price: int  # whole KES: the admin's figure, else the listed price
    price_source: str = Field(max_length=8)  # admin | listing
    channel: str | None = None  # e.g. instagram, whatsapp, walk-in
    status: str = Field(max_length=10)  # SOLD | COLLECTED | CANCELLED
    sold_by: str
    fb_marked: bool = False  # SOLD line added to the Facebook caption
    sold_at: datetime = Field(default_factory=utcnow, sa_type=UTCDateTime)
    collected_at: datetime | None = Field(default=None, sa_type=UTCDateTime)


class Seller(SQLModel, table=True):
    """A parent selling through us (L-codes). Personal details are purged 30 days
    after the sale (Kenya DPA 2019, ENGINE_SPEC section 2); the row stays."""

    __tablename__ = "sellers"

    id: int | None = Field(default=None, primary_key=True)
    name: str | None = None
    whatsapp: str | None = None  # +2547XXXXXXXX
    consent_share: bool | None = None  # may buyers get the WhatsApp? None: not asked yet
    created_at: datetime = Field(default_factory=utcnow, sa_type=UTCDateTime)
    purge_after: datetime | None = Field(default=None, sa_type=UTCDateTime)
    purged_at: datetime | None = Field(default=None, sa_type=UTCDateTime)


class SellerFee(SQLModel, table=True):
    """Our listing fee for a seller listing, paid by M-Pesa."""

    __tablename__ = "seller_fees"

    id: int | None = Field(default=None, primary_key=True)
    listing_code: str = Field(foreign_key="listings.code", index=True)
    seller_id: int | None = Field(default=None, foreign_key="sellers.id")
    fee: int  # whole KES, as the admin typed it
    mpesa_ref: str = Field(max_length=12)
    recorded_by: str
    paid_at: datetime = Field(default_factory=utcnow, sa_type=UTCDateTime)


class Conversation(SQLModel, table=True):
    """One buyer DM thread on Instagram or the Facebook Page (Phase 5 inbox bridge).

    `handle` is the buyer's public name or username, shown on the ops card only.
    """

    __tablename__ = "conversations"
    __table_args__ = (UniqueConstraint("platform", "thread_id"),)

    id: int | None = Field(default=None, primary_key=True)
    platform: str = Field(max_length=10)  # instagram | messenger
    thread_id: str  # Meta's conversation id
    handle: str | None = None
    listing_code: str | None = Field(default=None, max_length=16)
    status: str = Field(default="OPEN", max_length=8, index=True)  # OPEN | DONE
    last_inbound_at: datetime | None = Field(default=None, sa_type=UTCDateTime)
    last_outbound_at: datetime | None = Field(default=None, sa_type=UTCDateTime)
    card_message_id: int | None = None  # the ops-group card, edited in place
    created_at: datetime = Field(default_factory=utcnow, sa_type=UTCDateTime)
    # Phase 5b replies. buyer_id: Meta's id for the buyer in this thread (the Send API
    # recipient). tier: T0 (ready answer) | T1 (model draft) | T2 (human only).
    # suggestion_seq goes up whenever the suggestion changes or a reply is sent, so a
    # Send button tapped twice, or on an old card, sends nothing.
    buyer_id: str | None = None
    tier: str | None = Field(default=None, max_length=4)
    suggestion: str | None = None
    suggestion_seq: int = 0


class InboxMessage(SQLModel, table=True):
    """One message in a buyer thread. `text` is cleared after 60 days (Kenya DPA 2019)."""

    __tablename__ = "messages"

    id: int | None = Field(default=None, primary_key=True)
    conversation_id: int = Field(foreign_key="conversations.id", index=True)
    meta_mid: str = Field(unique=True)
    direction: str = Field(max_length=3)  # in | out
    text: str | None = None
    has_attachment: bool = False
    sent_by: str | None = None  # out only: "app" (typed in Meta's app) or an admin id
    at: datetime = Field(sa_type=UTCDateTime)
