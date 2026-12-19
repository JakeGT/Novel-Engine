"""Optional hosted 18+/AUP gate and hard-red-line content-safety domain types (ADR-029).

Self-hosted/local installations run with no content filter and no AUP gate by default.
When enabled on a hosted multi-tenant deployment, the safety port checks only hard
illegal red-line categories (such as CSAM/CSAE, self-harm instructions, and extreme
illicit violence) and explicitly never blocks consensual adult fiction (``sexual``).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from backend.domain.errors import DomainError


class SafetySurface(StrEnum):
    AI_PROMPT = "ai_prompt"
    AI_OUTPUT = "ai_output"
    MEDIA_UPLOAD = "media_upload"


# Only hard illegal red-line categories are blocked by the built-in moderation mapper.
# Consensual adult romance/erotica ("sexual") is intentionally NOT in this set.
HARD_BLOCK_CATEGORIES: frozenset[str] = frozenset(
    {
        "sexual/minors",
        "self-harm/intent",
        "self-harm/instructions",
        "illicit/violent",
    }
)

DEFAULT_AUP_SUMMARY = (
    "By using assistant generation and media uploads on this hosted instance, you confirm "
    "you are at least 18 years old and agree not to generate, upload, or store illegal "
    "content, including any sexual content involving minors (CSAM/CSAE), non-consensual "
    "intimate imagery, or actionable self-harm or violence instructions. Consensual adult "
    "and dark fiction is permitted; accounts violating these rules may be suspended."
)


@dataclass(frozen=True)
class SafetyVerdict:
    allowed: bool
    categories: tuple[str, ...] = ()
    reason: str = ""
    provider: str = "noop"


@dataclass(frozen=True)
class AupStatus:
    required: bool
    version: str
    accepted: bool
    accepted_at: datetime | None = None
    summary: str = DEFAULT_AUP_SUMMARY


class AupAcceptanceRequiredError(DomainError):
    """Raised when a hosted site requires 18+/AUP acceptance before AI or media uploads."""

    status_code = 403
    code = "aup_acceptance_required"
    title = "Acceptable Use Policy required"

    def __init__(self, *, version: str, summary: str = DEFAULT_AUP_SUMMARY) -> None:
        super().__init__(
            "Please confirm the hosted Acceptable Use Policy (18+) before using AI generation or media uploads."
        )
        self.extensions = {
            "aup_version": version,
            "aup_summary": summary,
        }


class ContentSafetyBlockedError(DomainError):
    """Raised when the hosted content-safety hook blocks a hard-red-line request or upload."""

    status_code = 422
    code = "content_safety_blocked"
    title = "Content blocked by hosted safety policy"

    def __init__(
        self,
        detail: str = "This request was blocked by the hosted site's safety policy.",
        *,
        categories: tuple[str, ...] = (),
        surface: SafetySurface = SafetySurface.AI_PROMPT,
    ) -> None:
        super().__init__(detail)
        self.extensions = {
            "surface": surface.value,
            "categories": list(categories),
        }


__all__ = [
    "DEFAULT_AUP_SUMMARY",
    "HARD_BLOCK_CATEGORIES",
    "AupAcceptanceRequiredError",
    "AupStatus",
    "ContentSafetyBlockedError",
    "SafetySurface",
    "SafetyVerdict",
]
