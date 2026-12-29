"""Application service compiling and exporting the active branch's manuscript (ADR-031, WRT-006)."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from backend.core.logging import log_event
from backend.domain.canon.plans import PlanItem, PlanKind
from backend.domain.errors import ValidationError
from backend.domain.identity import AccessScope
from backend.domain.manuscript import (
    MIME_TYPES,
    ChapterGrouping,
    CompiledManuscript,
    ExportFormat,
    FrontMatter,
    LatexDocClass,
    ManuscriptSceneInput,
    TkExportMode,
    compile_manuscript,
    export_docx,
    export_epub,
    export_latex,
    export_markdown,
    safe_export_filename,
)
from backend.domain.tenancy import Permission
from backend.services.story_scenes import load_reading_order_scenes

logger = logging.getLogger(__name__)


def _render_export(
    compiled: CompiledManuscript,
    export_format: ExportFormat,
    *,
    latex_class: LatexDocClass,
    book_seed: str,
) -> bytes:
    if export_format == "markdown":
        return export_markdown(compiled)
    if export_format == "docx":
        return export_docx(compiled, preset="clean")
    if export_format == "docx_manuscript":
        return export_docx(compiled, preset="shunn")
    if export_format == "epub":
        return export_epub(compiled, book_seed=book_seed)
    if export_format == "latex":
        return export_latex(compiled, document_class=latex_class)
    raise ValidationError(f"Unsupported export format: {export_format}")


class ManuscriptService:
    """Zero-token service for reading the compiled manuscript and exporting book formats."""

    def __init__(
        self,
        *,
        reader: Any,
        journal: Any,
        studio_store: Any,
        sources: Any,
        tenancy: Any = None,
        local_mode: bool = False,
    ) -> None:
        self._reader = reader
        self._journal = journal
        self._studio_store = studio_store
        self._sources = sources
        self._tenancy = tenancy
        self._local_mode = local_mode

    async def _authorize(
        self, scope: AccessScope, workspace_id: str, project_id: str, permission: Permission
    ) -> None:
        if self._local_mode or self._tenancy is None:
            return
        await self._tenancy.require_project(scope, workspace_id, project_id, permission)

    async def _default_title(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        plan_items: list[PlanItem],
    ) -> str:
        story = next((i for i in plan_items if i.kind is PlanKind.STORY and i.is_active), None)
        if story is not None and story.title.strip():
            return story.title.strip()
        if not self._local_mode and self._tenancy is not None:
            try:
                projects = await self._tenancy.list_projects(scope, workspace_id)
                match = next((p for p in projects if p.id == project_id), None)
                if match is not None and match.name.strip():
                    return match.name.strip()
            except Exception as error:  # noqa: BLE001 - fall back to untitled export
                log_event(
                    logger,
                    "manuscript.default_title_lookup_failed",
                    level=logging.WARNING,
                    exc_info=True,
                    error_type=type(error).__name__,
                )
        return "Untitled Manuscript"

    async def compile(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        *,
        grouping: ChapterGrouping = "beats_as_chapters",
        tk_mode: TkExportMode = "keep",
        scene_break: str = "* * *",
        title: str | None = None,
        subtitle: str = "",
        author_name: str = "",
        epigraph: str = "",
        include_unwritten: bool = False,
    ) -> CompiledManuscript:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_READ)
        loaded = await load_reading_order_scenes(
            reader=self._reader,
            journal=self._journal,
            studio_store=self._studio_store,
            sources=self._sources,
            workspace_id=workspace_id,
            project_id=project_id,
        )
        entities = await self._reader.list_entities(
            workspace_id=workspace_id, project_id=project_id, include_retired=True, limit=5000
        )
        entity_names = {e.id: e.name for e in entities}

        scene_inputs: list[ManuscriptSceneInput] = []
        for sc in loaded.scenes:
            pov_id = next(iter(sc.item.refs_as("point_of_view")), None)
            pov_name = entity_names.get(pov_id, pov_id) if pov_id else None
            scene_inputs.append(
                ManuscriptSceneInput(
                    plan_id=sc.item.id,
                    scene_number=sc.scene_number,
                    title=sc.item.title,
                    arc_id=sc.arc_id,
                    arc_title=sc.arc_title,
                    beat_id=sc.beat_id,
                    beat_title=sc.beat_title,
                    pov_name=pov_name,
                    source_id=sc.source_id,
                    version_id=sc.version_id,
                    raw_content=sc.raw_content,
                )
            )

        resolved_title = (title or "").strip() or await self._default_title(
            scope, workspace_id, project_id, list(loaded.items_by_id.values())
        )
        return await asyncio.to_thread(
            compile_manuscript,
            scene_inputs,
            front_matter=FrontMatter(
                title=resolved_title,
                subtitle=subtitle.strip(),
                author_name=author_name.strip(),
                epigraph=epigraph.strip(),
            ),
            branch_id=loaded.branch_id,
            grouping=grouping,
            tk_mode=tk_mode,
            scene_break=scene_break,
            include_unwritten=include_unwritten,
        )

    async def export_with_meta(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        *,
        export_format: ExportFormat,
        grouping: ChapterGrouping = "beats_as_chapters",
        tk_mode: TkExportMode = "keep",
        scene_break: str = "* * *",
        title: str | None = None,
        subtitle: str = "",
        author_name: str = "",
        epigraph: str = "",
        latex_class: LatexDocClass = "book",
    ) -> tuple[bytes, str, str, CompiledManuscript]:
        compiled = await self.compile(
            scope,
            workspace_id,
            project_id,
            grouping=grouping,
            tk_mode=tk_mode,
            scene_break=scene_break,
            title=title,
            subtitle=subtitle,
            author_name=author_name,
            epigraph=epigraph,
            include_unwritten=False,
        )
        if compiled.written_scenes == 0:
            raise ValidationError("Write at least one scene before exporting your manuscript.")

        payload = await asyncio.to_thread(
            _render_export,
            compiled,
            export_format,
            latex_class=latex_class,
            book_seed=f"{workspace_id}:{project_id}",
        )
        filename = safe_export_filename(compiled.front_matter.title, export_format)
        return payload, MIME_TYPES[export_format], filename, compiled

    async def export(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        *,
        export_format: ExportFormat,
        grouping: ChapterGrouping = "beats_as_chapters",
        tk_mode: TkExportMode = "keep",
        scene_break: str = "* * *",
        title: str | None = None,
        subtitle: str = "",
        author_name: str = "",
        epigraph: str = "",
        latex_class: LatexDocClass = "book",
    ) -> tuple[bytes, str, str]:
        payload, media_type, filename, _ = await self.export_with_meta(
            scope,
            workspace_id,
            project_id,
            export_format=export_format,
            grouping=grouping,
            tk_mode=tk_mode,
            scene_break=scene_break,
            title=title,
            subtitle=subtitle,
            author_name=author_name,
            epigraph=epigraph,
            latex_class=latex_class,
        )
        return payload, media_type, filename


__all__ = ["ManuscriptService"]
