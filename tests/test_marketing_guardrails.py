"""Guardrails: Meta's API is called only from marketing/publish.py (Phase 3), and
nothing calls TikTok's posting API (TikTok stays manual until an audited app)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

SRC = Path(__file__).parent.parent / "src" / "baby_arb"
PACKAGES = ["marketing", "posting"]
META = re.compile(r"graph\.facebook\.com|graph\.instagram\.com|facebook\.com/v\d", re.IGNORECASE)
TIKTOK = re.compile(r"open-api\.tiktok\.com|open\.tiktokapis\.com", re.IGNORECASE)
PUBLISHER = SRC / "marketing" / "publish.py"


@pytest.mark.parametrize("package", PACKAGES)
def test_meta_endpoints_only_in_the_publisher(package):
    offenders = [
        str(p.relative_to(SRC))
        for p in (SRC / package).rglob("*.py")
        if p != PUBLISHER and META.search(p.read_text(encoding="utf-8"))
    ]
    assert offenders == [], f"Meta calls outside marketing/publish.py: {offenders}"


@pytest.mark.parametrize("package", PACKAGES)
def test_no_tiktok_posting_api(package):
    offenders = [
        str(p.relative_to(SRC))
        for p in (SRC / package).rglob("*.py")
        if TIKTOK.search(p.read_text(encoding="utf-8"))
    ]
    assert offenders == [], f"TikTok API calls found: {offenders}"


def test_publishing_is_off_by_default():
    from baby_arb.config import Settings

    assert Settings.model_fields["meta_publish_enabled"].default is False
