"""Unit tests for SSRF guard, redirect checks, and query-only web research validation (ADR-027)."""

from __future__ import annotations

import pytest

from backend.core.ssrf import UnsafeOutboundURLError, validate_outbound_url
from backend.domain.errors import ValidationError
from backend.domain.research import validate_research_query

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://example.com/page",
        "file:///etc/passwd",
        "https://user:pass@example.com/page",
        "https://127.0.0.1/secret",
        "https://10.0.0.1/internal",
        "https://192.168.1.5/router",
        "https://172.16.0.1/admin",
        "https://169.254.169.254/latest/meta-data/",
        "https://100.64.0.1/cgnat",
        "https://[::1]/loopback",
        "https://[::ffff:127.0.0.1]/mapped",
        "https://metadata.google.internal/computeMetadata/v1/",
        "https://localhost:8000/health",
    ],
)
def test_blocks_unsafe_urls(bad_url: str) -> None:
    with pytest.raises(UnsafeOutboundURLError):
        validate_outbound_url(bad_url)


def test_blocks_hostname_resolving_to_private_ip() -> None:
    with pytest.raises(UnsafeOutboundURLError):
        validate_outbound_url("https://rebind.example.org/", resolver=lambda _h, _p: ["10.1.2.3"])


def test_allows_public_https_url() -> None:
    url = validate_outbound_url(
        "https://example.org/history", resolver=lambda _h, _p: ["93.184.216.34"]
    )
    assert url == "https://example.org/history"


def test_query_only_validation_rejects_prose_and_mentions() -> None:
    assert (
        validate_research_query("18th century harbour lanterns") == "18th century harbour lanterns"
    )
    with pytest.raises(ValidationError):
        validate_research_query("Check what @Mara saw")
    with pytest.raises(ValidationError):
        validate_research_query("Find [[Lantern Harbor]] history")
    with pytest.raises(ValidationError):
        validate_research_query("line one\nline two")
    with pytest.raises(ValidationError):
        validate_research_query("word " * 35)
    with pytest.raises(ValidationError):
        validate_research_query("a" * 205)
