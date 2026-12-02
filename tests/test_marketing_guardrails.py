"""Guardrails: Meta's API is called only from marketing/publish.py (Phase 3), and
TikTok's API only from marketing/tiktok.py, which only uploads inbox drafts (the
creator posts them); nothing posts to TikTok directly."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

SRC = Path(__file__).parent.parent / "src" / "baby_arb"
PACKAGES = ["marketing", "posting"]
META = re.compile(r"graph\.facebook\.com|graph\.instagram\.com|facebook\.com/v\d", re.IGNORECASE)
TIKTOK = re.compile(r"open-api\.tiktok\.com|open\.tiktokapis\.com", re.IGNORECASE)
PUBLISHER = SRC / "marketing" / "publish.py"
TIKTOK_CLIENT = SRC / "marketing" / "tiktok.py"


@pytest.mark.parametrize("package", PACKAGES)
def test_meta_endpoints_only_in_the_publisher(package):
    offenders = [
        str(p.relative_to(SRC))
        for p in (SRC / package).rglob("*.py")
        if p != PUBLISHER and META.search(p.read_text(encoding="utf-8"))
    ]
    assert offenders == [], f"Meta calls outside marketing/publish.py: {offenders}"


@pytest.mark.parametrize("package", PACKAGES)
def test_tiktok_endpoints_only_in_the_tiktok_client(package):
    offenders = [
        str(p.relative_to(SRC))
        for p in (SRC / package).rglob("*.py")
        if p != TIKTOK_CLIENT and TIKTOK.search(p.read_text(encoding="utf-8"))
    ]
    assert offenders == [], f"TikTok API calls outside marketing/tiktok.py: {offenders}"


def test_tiktok_never_direct_posts():
    text = TIKTOK_CLIENT.read_text(encoding="utf-8")
    assert "/post/publish/video/init" not in text  # Direct Post endpoint
    assert "video.publish" not in text  # Direct Post scope
    assert "/post/publish/inbox/video/init/" in text


def test_tiktok_drafts_off_by_default():
    from baby_arb.config import Settings

    assert Settings.model_fields["tiktok_drafts_enabled"].default is False


def test_publishing_is_off_by_default():
    from baby_arb.config import Settings

    assert Settings.model_fields["meta_publish_enabled"].default is False
