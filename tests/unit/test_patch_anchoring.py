"""Unit tests for quote-anchored targeted patch relocation (ADR-027)."""

from __future__ import annotations

import pytest

from backend.domain.patches import TextAnchor, make_anchor, relocate_anchor

pytestmark = pytest.mark.unit


def test_exact_offset_match() -> None:
    text = "Mara waited on the quay. The lamps were out. Tobin came late."
    anchor = make_anchor(text, "v1", 25, 44)
    assert anchor.quote == "The lamps were out."
    assert relocate_anchor(text, anchor) == (25, 44)


def test_relocates_shifted_offset_via_prefix_quote_suffix() -> None:
    original = "Cold salt wind blew. The lamps were out. Nobody spoke."
    anchor = make_anchor(original, "v1", 21, 40)
    edited = "Intro sentence added here. " + original
    found = relocate_anchor(edited, anchor)
    assert found is not None
    assert edited[found[0] : found[1]] == "The lamps were out."


def test_disambiguates_duplicate_quotes_using_context_similarity() -> None:
    original = "Alpha room. The bell rang. Quiet hall. Later dock. The bell rang. Dark tide."
    first_pos = original.index("The bell rang.")
    second_pos = original.rindex("The bell rang.")
    anchor = make_anchor(original, "v1", second_pos, second_pos + len("The bell rang."))
    edited = "Added prologue! " + original.replace("Later dock.", "Later wet dock.")
    found = relocate_anchor(edited, anchor)
    assert found is not None
    assert found[0] > first_pos + 20
    assert edited[found[0] : found[1]] == "The bell rang."


def test_returns_none_when_quote_deleted_or_ambiguous() -> None:
    text = "One sentence here. Another sentence there."
    deleted = TextAnchor(version_id="v1", start=0, end=10, quote="Ghost line.")
    assert relocate_anchor(text, deleted) is None

    dup_text = "Wait here. Wait here."
    ambiguous = TextAnchor(version_id="v1", start=99, end=109, quote="Wait here.")
    assert relocate_anchor(dup_text, ambiguous) is None
