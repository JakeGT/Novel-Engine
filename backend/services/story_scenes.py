"""Shared batch loader for reading-order scenes and their latest manuscript versions.

Eliminates duplicated N+1 per-scene version-history fetches across the Revision Inbox,
Pacing Dashboard, Simulated Beta Reader, and Manuscript Compiler services.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from backend.domain.canon.plans import PlanItem, PlanKind
from backend.domain.knowledge import reading_order
from backend.domain.sources import SourceVersion


@dataclass(frozen=True)
class LoadedStoryScene:
    """One scene in reading order alongside its latest saved prose (if any)."""

    scene_number: int
    item: PlanItem
    source_id: str | None
    version: SourceVersion | None
    arc_id: str | None
    arc_title: str | None
    beat_id: str | None
    beat_title: str | None

    @property
    def raw_content(self) -> str:
        return self.version.content if self.version is not None else ""

    @property
    def version_id(self) -> str | None:
        return self.version.id if self.version is not None else None


@dataclass(frozen=True)
class LoadedStoryScenes:
    """Batch-loaded plan items and reading-order scenes for one working branch."""

    branch_id: str | None
    root_branch_id: str
    items_by_id: dict[str, PlanItem]
    scenes: tuple[LoadedStoryScene, ...]


def ancestors(
    scene: PlanItem, by_id: dict[str, PlanItem]
) -> tuple[str | None, str | None, str | None, str | None]:
    """Return ``(arc_id, arc_title, beat_id, beat_title)`` walking up ``parent_id``."""
    arc_id: str | None = None
    arc_title: str | None = None
    beat_id: str | None = None
    beat_title: str | None = None
    seen: set[str] = set()
    cur = scene.parent_id
    while cur and cur not in seen:
        seen.add(cur)
        parent = by_id.get(cur)
        if parent is None:
            break
        if parent.kind is PlanKind.BEAT and beat_id is None:
            beat_id, beat_title = parent.id, parent.title
        elif parent.kind is PlanKind.ARC and arc_id is None:
            arc_id, arc_title = parent.id, parent.title
        cur = parent.parent_id
    return arc_id, arc_title, beat_id, beat_title


async def load_reading_order_scenes(
    *,
    reader: Any,
    journal: Any,
    studio_store: Any,
    sources: Any,
    workspace_id: str,
    project_id: str,
    limit: int = 5000,
) -> LoadedStoryScenes:
    """Load reading-order scenes and their latest versions in O(1) queries."""
    branch = await journal.working_branch(workspace_id=workspace_id, project_id=project_id)
    branch_id = None if branch.is_root else branch.id
    items = await reader.list_plan_items(
        workspace_id=workspace_id, project_id=project_id, limit=limit
    )
    by_id = {item.id: item for item in items}
    order = reading_order(items)
    manuscripts: dict[str, str] = dict(
        await studio_store.manuscripts_for(
            workspace_id=workspace_id, project_id=project_id, branch_id=branch.id
        )
    )
    source_ids = [manuscripts[sc.id] for sc in order if sc.id in manuscripts]
    latest_by_source: dict[str, SourceVersion] = {}
    if source_ids:
        latest_by_source = await sources.latest_versions_for(workspace_id, project_id, source_ids)

    loaded: list[LoadedStoryScene] = []
    for idx, scene in enumerate(order, start=1):
        source_id = manuscripts.get(scene.id)
        version = latest_by_source.get(source_id) if source_id is not None else None
        arc_id, arc_title, beat_id, beat_title = ancestors(scene, by_id)
        loaded.append(
            LoadedStoryScene(
                scene_number=idx,
                item=scene,
                source_id=source_id,
                version=version,
                arc_id=arc_id,
                arc_title=arc_title,
                beat_id=beat_id,
                beat_title=beat_title,
            )
        )
    return LoadedStoryScenes(
        branch_id=branch_id,
        root_branch_id=branch.id,
        items_by_id=by_id,
        scenes=tuple(loaded),
    )


__all__ = ["LoadedStoryScene", "LoadedStoryScenes", "ancestors", "load_reading_order_scenes"]
