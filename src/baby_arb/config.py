"""Application configuration loaded from environment.

All operating parameters live here as a single source of truth.
Environment overrides are explicit in `.env.example`.
"""

from __future__ import annotations

from decimal import Decimal
from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings, loaded once per process."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # External APIs
    ebay_app_id: str | None = None
    ebay_cert_id: str | None = None
    ebay_environment: str = "PRODUCTION"

    cpsc_api_base: str = "https://www.saferproducts.gov/RestWebServices/Recall"

    dhl_api_key: str | None = None
    dhl_account_number: str | None = None

    fx_provider: str = "openexchangerates"
    fx_api_key: str | None = None

    telegram_bot_token: str | None = None
    telegram_chat_id: str | None = None

    # Demand APIs
    jiji_api_key: str | None = None
    facebook_app_id: str | None = None
    facebook_app_secret: str | None = None
    facebook_access_token: str | None = None

    # Marketing engine (docs/marketing/ENGINE_SPEC.md)
    # TELEGRAM_BOT_TOKEN above is the shop bot's token.
    telegram_admin_ids: str = ""  # comma-separated Telegram user IDs
    telegram_ops_chat_id: int | None = None  # the "babyReShop Ops" group

    meta_app_id: str | None = None
    meta_app_secret: str | None = None
    meta_page_id: str | None = None
    meta_ig_user_id: str | None = None
    meta_system_user_token: str | None = None
    meta_ad_account_id: str | None = None
    # Phase 3: publish approved slots to IG + the Page. Off: slot reminders as before.
    meta_publish_enabled: bool = False
    inbox_enabled: bool = False  # Phase 5a: poll buyer DMs into ops cards (read-only)
    # Phase 5b: the Send button and replies-to-card go to the buyer (always an admin tap).
    inbox_replies_enabled: bool = False
    # The text buyers get for "where/pickup?" (Decision 2). Unset: those go to a human.
    pickup_line: str | None = None
    # TikTok drafts (marketing/tiktok.py): the clean video goes to the TikTok inbox.
    tiktok_client_key: str | None = None
    tiktok_client_secret: str | None = None
    tiktok_redirect_uri: str = "https://ndethi.github.io/baby-arb-ke/site/tiktok-callback.html"
    tiktok_token_file: str = "data/cache/tiktok_token.json"  # gitignored; refresh token rotates
    tiktok_drafts_enabled: bool = False

    llm_provider: str = "openrouter"  # openrouter | nvidia
    llm_model: str = "nvidia/nemotron-3.5-super-vl:free"
    llm_fallback_provider: str | None = "nvidia"
    llm_fallback_model: str | None = "nvidia/nemotron-3.5-super-vl-120b-a12b"
    llm_reasoning: bool = False  # OpenRouter reasoning; off keeps short answers short
    llm_daily_cap_usd: Decimal = Field(default=Decimal("1"))
    # Free-tier models cost $0, so a call-count cap also protects rate limits.
    llm_daily_call_cap: int = 200
    # USD per million tokens for the configured models (0 for free tiers).
    llm_price_in_per_mtok: Decimal = Field(default=Decimal("0"))
    llm_price_out_per_mtok: Decimal = Field(default=Decimal("0"))
    nvidia_api_key: str | None = None
    openrouter_api_key: str | None = None
    # AI backdrops (render/backdrops.py): an image model draws empty scenes only; the
    # real photo goes on top, unaltered. Same daily cap as above.
    # cloudflare: Workers AI FLUX.1 schnell (free daily allowance); gemini: paid tier only.
    image_provider: str = "cloudflare"  # cloudflare | gemini
    image_model: str = "@cf/black-forest-labs/flux-1-schnell"
    image_price_usd: Decimal = Field(default=Decimal("0"))  # per generated image
    cf_account_id: str | None = None
    cf_api_token: str | None = None
    gemini_api_key: str | None = None
    backdrops_enabled: bool = False  # use the library in renders (off: blurred photo)
    backdrops_dir: str = "data/cache/backdrops"  # gitignored library of approved scenes

    # Phase 1 rendering. Photos land in <assets>/raw/<code>/, renders in
    # <assets>/ready/<code>/r<round>/ (both gitignored).
    marketing_assets_dir: str = "assets"
    render_browser_channel: str | None = None  # e.g. "chrome"; default tries bundled first

    # Phase 2 identify: online lookup through Brave Search (free tier).
    brave_search_api_key: str | None = None
    brave_daily_call_cap: int = 50

    # Storage
    database_url: str = "sqlite:///./data/baby_arb.db"

    # Operating parameters — these are the dials of the business.
    margin_floor_pct: Decimal = Field(default=Decimal("50"))
    max_auto_buy_usd: Decimal = Field(default=Decimal("200"))
    target_sell_through_days: int = 45

    default_carseat_dom_ceiling_years: int = 6

    ke_duty_pct: Decimal = Field(default=Decimal("25"))
    ke_vat_pct: Decimal = Field(default=Decimal("16"))
    ke_idf_pct: Decimal = Field(default=Decimal("3.5"))
    ke_rdl_pct: Decimal = Field(default=Decimal("2"))

    # FX cache TTL
    fx_cache_ttl_hours: int = 12

    # CPSC cache TTL
    cpsc_cache_ttl_hours: int = 24

    # Logging
    log_level: str = "INFO"

    @property
    def admin_ids(self) -> frozenset[int]:
        """Telegram user IDs allowed to command the shop bot."""
        return frozenset(
            int(part) for part in self.telegram_admin_ids.replace(" ", "").split(",") if part
        )


@lru_cache
def get_settings() -> Settings:
    """Get cached settings singleton."""
    return Settings()
