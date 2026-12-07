"""The single gateway for every model call (ENGINE_SPEC section 10).

- Providers are OpenAI-compatible chat endpoints: OpenRouter's free Nemotron
  first (reasoning off unless LLM_REASONING=true), NVIDIA's hosted API as the
  fallback. An empty completion counts as an error.
- Before each call the daily cap is checked: total cost against
  LLM_DAILY_CAP_USD and call count against LLM_DAILY_CALL_CAP, per Nairobi
  calendar day. Over the cap no call is made.
- Every attempt is written to `llm_calls` (ok, error or capped).
- Never raises for provider problems: callers get `degraded=True` and must
  fall back to asking the admin or a fixed template.
- `generate_image` draws backdrops only (Cloudflare Workers AI FLUX.1 schnell, or
  Gemini); it shares the same cap and log, at IMAGE_PRICE_USD per image.
"""

from __future__ import annotations

import base64
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import structlog
from sqlalchemy import func
from sqlalchemy.engine import Engine
from sqlmodel import Session, col, select

from baby_arb.config import Settings, get_settings
from baby_arb.posting.tables import LlmCall, utcnow
from baby_arb.storage.db import get_engine

logger = structlog.get_logger()

NAIROBI = ZoneInfo("Africa/Nairobi")

PROVIDERS: dict[str, str] = {
    "nvidia": "https://integrate.api.nvidia.com/v1",
    "openrouter": "https://openrouter.ai/api/v1",
}

TIMEOUT_SECONDS = 60.0
GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta"
CF_BASE = "https://api.cloudflare.com/client/v4/accounts"
CF_STEPS = 8  # FLUX.1 schnell's maximum; it takes only a prompt and steps (square output)
IMAGE_TIMEOUT_SECONDS = 120.0


@dataclass(frozen=True)
class LLMResult:
    """Outcome of a model call."""

    text: str | None
    degraded: bool
    reason: str | None = None
    provider: str | None = None
    model: str | None = None


@dataclass(frozen=True)
class ImageResult:
    """Outcome of an image generation call."""

    data: bytes | None
    degraded: bool
    reason: str | None = None
    mime: str | None = None
    model: str | None = None


def _api_key(settings: Settings, provider: str) -> str | None:
    if provider == "nvidia":
        return settings.nvidia_api_key
    if provider == "openrouter":
        return settings.openrouter_api_key
    return None


def _nairobi_day_start_utc(now: datetime) -> datetime:
    """UTC instant of the most recent Nairobi midnight (all stored times are UTC)."""
    local = now.astimezone(NAIROBI)
    start_local = datetime.combine(local.date(), time.min, tzinfo=NAIROBI)
    return start_local.astimezone(UTC)


def usage_today(session: Session, now: datetime) -> tuple[Decimal, int]:
    """Return (cost_usd, call_count) of non-capped calls since Nairobi midnight."""
    start = _nairobi_day_start_utc(now)
    end = start + timedelta(days=1)
    row = session.exec(
        select(func.coalesce(func.sum(LlmCall.cost_usd), 0), func.count(col(LlmCall.id))).where(
            LlmCall.at >= start, LlmCall.at < end, LlmCall.status != "capped"
        )
    ).one()
    return Decimal(str(row[0])), int(row[1])


def _cost(settings: Settings, tokens_in: int, tokens_out: int) -> Decimal:
    million = Decimal(1_000_000)
    return (
        Decimal(tokens_in) * settings.llm_price_in_per_mtok
        + Decimal(tokens_out) * settings.llm_price_out_per_mtok
    ) / million


def _log(session: Session, **fields: Any) -> None:
    session.add(LlmCall(**fields))
    session.commit()


def complete(
    purpose: str,
    messages: Sequence[dict[str, Any]],
    *,
    max_tokens: int = 600,
    temperature: float = 0.2,
    settings: Settings | None = None,
    engine: Engine | None = None,
    client: httpx.Client | None = None,
    now: datetime | None = None,
) -> LLMResult:
    """Run one chat completion through the configured providers.

    Args:
        purpose: Short label logged with the call (e.g. "caption", "edit_parse").
        messages: OpenAI-style chat messages.
        max_tokens: Completion token limit.
        temperature: Sampling temperature.
        settings: Override settings (tests).
        engine: Override database engine (tests).
        client: Override HTTP client (tests).
        now: Override the current time (tests).

    Returns:
        LLMResult with text, or degraded=True and a reason. Never raises for
        cap, configuration or provider errors.
    """
    settings = settings or get_settings()
    now = now or utcnow()
    attempts = [(settings.llm_provider, settings.llm_model)]
    if settings.llm_fallback_provider and settings.llm_fallback_model:
        attempts.append((settings.llm_fallback_provider, settings.llm_fallback_model))

    with Session(engine or get_engine()) as session:
        spent, calls = usage_today(session, now)
        if spent >= settings.llm_daily_cap_usd or calls >= settings.llm_daily_call_cap:
            reason = f"daily cap reached ({calls} calls, ${spent:.4f})"
            _log(session, purpose=purpose, provider=attempts[0][0], model=attempts[0][1],
                 status="capped", error=reason, at=now)
            logger.info("LLM capped", purpose=purpose, reason=reason)
            return LLMResult(None, True, reason)

        errors: list[str] = []
        owns_client = client is None
        http = client or httpx.Client(timeout=TIMEOUT_SECONDS)
        try:
            for provider, model in attempts:
                key = _api_key(settings, provider)
                base = PROVIDERS.get(provider)
                if not key or not base:
                    errors.append(f"{provider}: not configured")
                    continue
                payload: dict[str, Any] = {
                    "model": model,
                    "messages": list(messages),
                    "max_tokens": max_tokens,
                    "temperature": temperature,
                }
                if provider == "openrouter":
                    # Nemotron "thinks" by default and can spend the whole budget on it.
                    payload["reasoning"] = {"enabled": settings.llm_reasoning}
                try:
                    resp = http.post(
                        f"{base}/chat/completions",
                        headers={"Authorization": f"Bearer {key}"},
                        json=payload,
                    )
                    resp.raise_for_status()
                    body = resp.json()
                    text = body["choices"][0]["message"]["content"]
                    usage = body.get("usage") or {}
                    tokens_in = int(usage.get("prompt_tokens", 0))
                    tokens_out = int(usage.get("completion_tokens", 0))
                    if not isinstance(text, str) or not text.strip():
                        raise ValueError("empty completion (token budget spent or no content)")
                except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
                    message = f"{type(exc).__name__}: {str(exc)[:200]}"
                    errors.append(f"{provider}: {message}")
                    _log(session, purpose=purpose, provider=provider, model=model,
                         status="error", error=message, at=now)
                    continue
                _log(session, purpose=purpose, provider=provider, model=model, status="ok",
                     tokens_in=tokens_in, tokens_out=tokens_out,
                     cost_usd=_cost(settings, tokens_in, tokens_out), at=now)
                return LLMResult(text.strip(), False, None, provider, model)
        finally:
            if owns_client:
                http.close()

    reason = "; ".join(errors) or "no provider configured"
    logger.warning("LLM degraded", purpose=purpose, reason=reason)
    return LLMResult(None, True, reason)


def _over_cap(settings: Settings, session: Session, now: datetime) -> str | None:
    """Why no call may be made now, or None."""
    spent, calls = usage_today(session, now)
    if spent >= settings.llm_daily_cap_usd or calls >= settings.llm_daily_call_cap:
        return f"daily cap reached ({calls} calls, ${spent:.4f})"
    return None


def _image_part(body: dict[str, Any]) -> tuple[bytes, str]:
    """The first inline image in a generateContent response."""
    for cand in body.get("candidates") or []:
        for part in (cand.get("content") or {}).get("parts") or []:
            inline = part.get("inlineData") or part.get("inline_data")
            if inline and inline.get("data"):
                mime = str(inline.get("mimeType") or inline.get("mime_type") or "image/png")
                return base64.b64decode(inline["data"], validate=True), mime
    reason = (body.get("promptFeedback") or {}).get("blockReason")
    raise ValueError(f"no image in response{f' (blocked: {reason})' if reason else ''}")


def _image_request(settings: Settings, prompt: str, aspect_ratio: str
                   ) -> tuple[str, dict[str, str], dict[str, Any]] | str:
    """(url, headers, body) for the configured image provider, or why it can't run."""
    provider, model = settings.image_provider, settings.image_model
    if provider == "cloudflare":
        if not (settings.cf_account_id and settings.cf_api_token):
            return "cloudflare: not configured (CF_ACCOUNT_ID, CF_API_TOKEN)"
        return (f"{CF_BASE}/{settings.cf_account_id}/ai/run/{model}",
                {"Authorization": f"Bearer {settings.cf_api_token}"},
                {"prompt": prompt, "steps": CF_STEPS})
    if provider == "gemini":
        if not settings.gemini_api_key:
            return "gemini: not configured (GEMINI_API_KEY)"
        return (f"{GEMINI_BASE}/models/{model}:generateContent",
                {"x-goog-api-key": settings.gemini_api_key},
                {"contents": [{"parts": [{"text": prompt}]}],
                 "generationConfig": {"responseModalities": ["IMAGE"],
                                      "imageConfig": {"aspectRatio": aspect_ratio}}})
    return f"unknown IMAGE_PROVIDER {provider}"


def _cf_image(body: dict[str, Any]) -> tuple[bytes, str]:
    """The image in a Workers AI response."""
    if not body.get("success"):
        raise ValueError(f"not successful: {str(body.get('errors'))[:200]}")
    return base64.b64decode(body["result"]["image"], validate=True), "image/jpeg"


def generate_image(
    purpose: str,
    prompt: str,
    *,
    aspect_ratio: str,
    settings: Settings | None = None,
    engine: Engine | None = None,
    client: httpx.Client | None = None,
    now: datetime | None = None,
) -> ImageResult:
    """Generate one image with the configured image provider and model.

    Args:
        purpose: Short label logged with the call (e.g. "backdrop").
        prompt: The text prompt. Callers must never ask for the product itself.
        aspect_ratio: "4:5", "9:16", ... (Cloudflare's FLUX returns a square; the
            template crops it to cover the canvas).
        settings: Override settings (tests).
        engine: Override database engine (tests).
        client: Override HTTP client (tests).
        now: Override the current time (tests).

    Returns:
        ImageResult with the image bytes, or degraded=True and a reason. Never
        raises for cap, configuration or provider errors.
    """
    settings = settings or get_settings()
    now = now or utcnow()
    provider, model = settings.image_provider, settings.image_model
    with Session(engine or get_engine()) as session:
        reason = _over_cap(settings, session, now)
        if reason:
            _log(session, purpose=purpose, provider=provider, model=model, status="capped",
                 error=reason, at=now)
            return ImageResult(None, True, reason)
        request = _image_request(settings, prompt, aspect_ratio)
        if isinstance(request, str):
            return ImageResult(None, True, request)
        url, headers, payload = request
        owns_client = client is None
        http = client or httpx.Client(timeout=IMAGE_TIMEOUT_SECONDS)
        try:
            resp = http.post(url, headers=headers, json=payload)
            if provider == "cloudflare" and resp.status_code < 500:
                data, mime = _cf_image(resp.json())  # errors come back as JSON with a 4xx
            else:
                resp.raise_for_status()
                data, mime = _image_part(resp.json())
        # binascii.Error (bad base64) is a ValueError.
        except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
            # Keys travel in headers and never in an error message (the Cloudflare
            # account ID is in the URL; it is not a secret).
            message = f"{type(exc).__name__}: {str(exc)[:200]}"
            _log(session, purpose=purpose, provider=provider, model=model, status="error",
                 error=message, at=now)
            logger.warning("image degraded", purpose=purpose, reason=message)
            return ImageResult(None, True, f"{provider}: {message}")
        finally:
            if owns_client:
                http.close()
        _log(session, purpose=purpose, provider=provider, model=model, status="ok",
             cost_usd=settings.image_price_usd, at=now)
        return ImageResult(data, False, None, mime, model)
