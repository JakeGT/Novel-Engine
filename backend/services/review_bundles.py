"""Zero-cost deterministic review bundle planning service (HAR-005, ADR-027)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from backend.domain.canon.plans import PlanKind
from backend.domain.identity import AccessScope
from backend.domain.subagent_bundles import (
    DEFAULT_DIMENSIONS,
    DEFAULT_MAX_BUNDLE_TOKENS,
    BundleSceneInput,
    ReviewBundlePlan,
    ReviewDimension,
    build_review_bundles,
)
from backend.domain.tenancy import Permission


class ReviewBundleService:
    def __init__(
        self,
        *,
        plan_service: Any = None,
        studio: Any = None,
        reader: Any = None,
        tenancy: Any = None,
        local_mode: bool = False,
    ) -> None:
        self._plans = plan_service
        self._studio = studio
        self._reader = reader
        self._tenancy = tenancy
        self._local_mode = local_mode

    async def _authorize(
        self, scope: AccessScope, workspace_id: str, project_id: str, permission: Permission
    ) -> None:
        if self._local_mode or self._tenancy is None:
            return
        await self._tenancy.require_project(scope, workspace_id, project_id, permission)

    async def gather_scenes(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        *,
        scene_ids: Sequence[str] | None = None,
    ) -> tuple[list[BundleSceneInput], dict[str, str]]:
        """Collect scene metadata and current prose without calling any model."""
        raw_items: list[Any] = []
        if self._plans is not None:
            outline = await self._plans.outline(scope, workspace_id, project_id)
            raw_items = [item for item in outline.items if item.kind is PlanKind.SCENE]
        elif self._reader is not None:
            items = await self._reader.list_plan_items(
                workspace_id=workspace_id, project_id=project_id
            )
            raw_items = [item for item in items if item.kind is PlanKind.SCENE]

        wanted = set(scene_ids) if scene_ids else None
        scenes: list[BundleSceneInput] = []
        prose_by_scene: dict[str, str] = {}
        for idx, item in enumerate(raw_items):
            if wanted is not None and item.id not in wanted:
                continue
            text = ""
            if self._studio is not None:
                try:
                    state = await self._studio.state(scope, workspace_id, project_id, item.id)
                    if state.current is not None:
                        text = state.current.content or ""
                except Exception:  # noqa: BLE001 - preview works even without prose
                    text = ""
            prose_by_scene[item.id] = text
            refs = tuple(dict.fromkeys(r.entity_id for r in (item.refs or ())))
            scenes.append(
                BundleSceneInput(
                    scene_id=item.id,
                    title=item.title,
                    order_key=idx,
                    entity_ids=refs,
                    prose_words=len(text.split()) if text else len((item.summary or "").split()),
                    prose_excerpt=(text or item.summary or "")[:1200],
                )
            )
        return scenes, prose_by_scene

    async def preview(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        *,
        scene_ids: Sequence[str] | None = None,
        dimensions: Sequence[ReviewDimension] | None = None,
        max_bundle_tokens: int = DEFAULT_MAX_BUNDLE_TOKENS,
    ) -> ReviewBundlePlan:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_READ)
        scenes, _ = await self.gather_scenes(scope, workspace_id, project_id, scene_ids=scene_ids)
        return build_review_bundles(
            scenes,
            dimensions=dimensions or DEFAULT_DIMENSIONS,
            max_bundle_tokens=max_bundle_tokens,
        )


__all__ = ["ReviewBundleService"]
