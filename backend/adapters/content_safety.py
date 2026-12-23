"""Content safety adapters implementing ContentSafetyPort (ADR-029).

``NoopContentSafety`` is the default for self-hosted/local installations and hosted
deployments that have not enabled automated moderation.

``HttpModerationContentSafety`` calls an operator-configured OpenAI-compatible
``/moderations`` endpoint (e.g., ``omni-moderation-latest`` or a self-hosted guard
service), blocking ONLY hard illegal red-line categories (``HARD_BLOCK_CATEGORIES``)
and explicitly never blocking consensual adult fiction (``sexual``). Story words and
image bytes are never written to logs.
"""

from __future__ import annotations

import base64
import logging
import time
from typing import Literal

import httpx

from backend.core.logging import log_event
from backend.domain.content_safety import (
    HARD_BLOCK_CATEGORIES,
    ContentSafetyBlockedError,
    SafetySurface,
    SafetyVerdict,
)
from backend.domain.errors import CapabilityUnavailableError

logger = logging.getLogger(__name__)

MAX_MODERATION_TEXT_CHARS = 32_000


class NoopContentSafety:
    """Default adapter: performs no external calls and allows all content."""

    @property
    def enabled(self) -> bool:
        return False

    async def check_text(
        self,
        text: str,
        *,
        surface: str,
        workspace_id: str = "",
        project_id: str = "",
    ) -> SafetyVerdict:
        del text, surface, workspace_id, project_id
        return SafetyVerdict(allowed=True, provider="noop")

    async def check_image(
        self,
        data: bytes,
        *,
        content_type: str,
        surface: str,
        workspace_id: str = "",
        project_id: str = "",
    ) -> SafetyVerdict:
        del data, content_type, surface, workspace_id, project_id
        return SafetyVerdict(allowed=True, provider="noop")


class HttpModerationContentSafety:
    """OpenAI-compatible ``/moderations`` safety hook targeting hard illegal categories only."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str = "",
        model: str = "omni-moderation-latest",
        check_text: bool = True,
        check_images: bool = True,
        fail_mode: Literal["closed", "open"] = "closed",
        media_fail_mode: Literal["closed", "open"] = "closed",
        timeout_seconds: float = 8.0,
        blocked_categories: frozenset[str] = HARD_BLOCK_CATEGORIES,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._model = model
        self._check_text = check_text
        self._check_images = check_images
        self._fail_mode = fail_mode
        self._media_fail_mode = media_fail_mode
        self._timeout = timeout_seconds
        self._blocked = blocked_categories
        self._transport = transport

    @property
    def enabled(self) -> bool:
        return bool(self._base_url)

    @property
    def checks_text(self) -> bool:
        return self.enabled and self._check_text

    def _endpoint(self) -> str:
        if self._base_url.endswith("/moderations"):
            return self._base_url
        return f"{self._base_url}/moderations"

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    def _extract_flagged_hard_categories(self, payload: dict[str, object]) -> tuple[str, ...]:
        results = payload.get("results")
        if not isinstance(results, list) or not results:
            raise ValueError("Missing moderation results")
        flagged: set[str] = set()
        for entry in results:
            categories = entry.get("categories") if isinstance(entry, dict) else None
            if (
                not isinstance(categories, dict)
                or not categories
                or not all(isinstance(hit, bool) for hit in categories.values())
            ):
                raise ValueError("Invalid moderation categories")
            for name, hit in categories.items():
                if bool(hit) and str(name) in self._blocked:
                    flagged.add(str(name))
        return tuple(sorted(flagged))

    async def _evaluate(
        self,
        *,
        input_payload: object,
        surface: SafetySurface,
        fail_mode: Literal["closed", "open"],
        workspace_id: str,
        project_id: str,
    ) -> SafetyVerdict:
        start = time.perf_counter()
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout,
                follow_redirects=False,
                transport=self._transport,
            ) as client:
                response = await client.post(
                    self._endpoint(),
                    headers=self._headers(),
                    json={"model": self._model, "input": input_payload},
                )
                response.raise_for_status()
                body = response.json()
                hits = self._extract_flagged_hard_categories(body if isinstance(body, dict) else {})
        except (httpx.HTTPError, ValueError) as error:
            duration_ms = round((time.perf_counter() - start) * 1000, 3)
            log_event(
                logger,
                "safety.check.error",
                level=logging.WARNING,
                surface=surface.value,
                fail_mode=fail_mode,
                workspace_id=workspace_id,
                project_id=project_id,
                duration_ms=duration_ms,
                error_type=type(error).__name__,
            )
            if fail_mode == "closed":
                raise CapabilityUnavailableError(
                    "The hosted content-safety service is temporarily unavailable; please retry shortly."
                ) from None
            return SafetyVerdict(allowed=True, reason="fail_open", provider="openai_moderation")

        duration_ms = round((time.perf_counter() - start) * 1000, 3)
        log_event(
            logger,
            "safety.check",
            level=logging.WARNING if hits else logging.INFO,
            surface=surface.value,
            allowed=not hits,
            categories=list(hits),
            workspace_id=workspace_id,
            project_id=project_id,
            duration_ms=duration_ms,
        )
        if hits:
            raise ContentSafetyBlockedError(
                "This content cannot be processed on this hosted site under its safety policy.",
                categories=hits,
                surface=surface,
            )
        return SafetyVerdict(allowed=True, provider="openai_moderation")

    async def check_text(
        self,
        text: str,
        *,
        surface: str,
        workspace_id: str = "",
        project_id: str = "",
    ) -> SafetyVerdict:
        if not self._check_text or not text.strip():
            return SafetyVerdict(allowed=True, provider="openai_moderation")
        if len(text) <= MAX_MODERATION_TEXT_CHARS:
            sample = text
        else:
            half = (MAX_MODERATION_TEXT_CHARS - 7) // 2
            sample = f"{text[:half]}\n[...]\n{text[-half:]}"
        return await self._evaluate(
            input_payload=sample,
            surface=SafetySurface(surface),
            fail_mode=self._fail_mode,
            workspace_id=workspace_id,
            project_id=project_id,
        )

    async def check_image(
        self,
        data: bytes,
        *,
        content_type: str,
        surface: str,
        workspace_id: str = "",
        project_id: str = "",
    ) -> SafetyVerdict:
        if not self._check_images or not data:
            return SafetyVerdict(allowed=True, provider="openai_moderation")
        encoded = base64.b64encode(data).decode("ascii")
        payload = [
            {
                "type": "image_url",
                "image_url": {"url": f"data:{content_type};base64,{encoded}"},
            }
        ]
        return await self._evaluate(
            input_payload=payload,
            surface=SafetySurface(surface),
            fail_mode=self._media_fail_mode,
            workspace_id=workspace_id,
            project_id=project_id,
        )


__all__ = ["HttpModerationContentSafety", "NoopContentSafety"]
