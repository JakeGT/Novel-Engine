"""Shared SendPreview & spend-confirmation helpers for AI-backed authoring services.

Ensures every AI estimate and execution passes ``media=[]``, ``limits=MediaLimits()``,
``role``, and ``project_id`` to ``SendPreviewService.preview`` and enforces both
``confirm_above_tokens`` (``UsageControlsService.confirm``) and ``ask_before_sending``.
"""

from __future__ import annotations

import math
from typing import Any

from backend.domain.context_parts import MediaLimits
from backend.domain.errors import DomainError
from backend.domain.identity import AccessScope
from backend.domain.usage_controls import NeedsConfirmation
from backend.services.send_preview import SendPreview, ask_before_sending, with_preview


def estimate_text_tokens(text: str, *, overhead: int = 0) -> int:
    """Word + character-floor token estimate immune to unspaced or CJK strings."""
    if not text:
        return overhead
    word_est = int(len(text.split()) * 4 / 3)
    char_est = math.ceil(len(text) / 4)
    return max(word_est, char_est) + overhead


async def build_send_preview(
    previews: Any,
    scope: AccessScope,
    workspace_id: str,
    project_id: str,
    *,
    role: str,
    estimated_tokens: int,
    words: int,
) -> SendPreview | None:
    """Build a ``SendPreview`` with exact role/project routing, catching only domain errors."""
    if previews is None:
        return None
    try:
        preview: SendPreview | None = await previews.preview(
            scope,
            workspace_id,
            media=[],
            limits=MediaLimits(),
            estimated_tokens=estimated_tokens,
            words=words,
            project_id=project_id,
            role=role,
        )
        return preview
    except DomainError:
        return None


async def confirm_ai_spend(
    *,
    controls: Any,
    workspace_id: str,
    project_id: str,
    estimated_tokens: int,
    confirmed_tokens: int | None,
    sending: SendPreview | None,
    doing: str,
) -> None:
    """Enforce both workspace/story ``confirm_above_tokens`` and ``ask_before_sending``."""
    threshold: int | None = None
    if controls is not None:
        limits = await controls.limits(workspace_id, project_id)
        threshold = getattr(limits, "confirm_above_tokens", None)
        try:
            await controls.confirm(
                workspace_id,
                project_id,
                estimated_tokens=estimated_tokens,
                confirmed_tokens=confirmed_tokens,
                doing=doing,
            )
        except NeedsConfirmation as ask:
            raise with_preview(ask, sending) from None
    ask_before_sending(
        sending,
        estimated_tokens=estimated_tokens,
        confirmed_tokens=confirmed_tokens,
        threshold=threshold,
        doing=doing,
    )


__all__ = ["build_send_preview", "confirm_ai_spend", "estimate_text_tokens"]
