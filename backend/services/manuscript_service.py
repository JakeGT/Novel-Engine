"""Application service compiling and exporting the active branch's manuscript (ADR-031, WRT-006)."""

from __future__ import annotations

from typing import Any

from backend.domain.canon.plans import PlanItem, PlanKind
from backend.domain.errors import NotFoundError, ValidationError
from backend.domain.identity import AccessScope
from backend.domain.knowledge import reading_order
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
                    return str(match.name.strip())
            except Exception:  # noqa: BLE001
                pass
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
        branch = await self._journal.working_branch(
            workspace_id=workspace_id, project_id=project_id
        )
        branch_id = None if branch.is_root else branch.id

        plan_items = await self._reader.list_plan_items(
            workspace_id=workspace_id, project_id=project_id
        )
        plan_by_id = {item.id: item for item in plan_items}
        ordered_scenes = reading_order(plan_items)

        entities = await self._reader.list_entities(
            workspace_id=workspace_id, project_id=project_id, include_retired=True, limit=1000
        )
        entity_names = {e.id: e.name for e in entities}

        manuscripts = dict(
            await self._studio_store.manuscripts_for(
                workspace_id=workspace_id, project_id=project_id, branch_id=branch.id
            )
        )

        def _ancestors(scene: PlanItem) -> tuple[PlanItem | None, PlanItem | None]:
            arc: PlanItem | None = None
            beat: PlanItem | None = None
            seen: set[str] = set()
            pid = scene.parent_id
            while pid and pid not in seen:
                seen.add(pid)
                parent = plan_by_id.get(pid)
                if parent is None:
                    break
                if parent.kind is PlanKind.BEAT and beat is None:
                    beat = parent
                elif parent.kind is PlanKind.ARC and arc is None:
                    arc = parent
                pid = parent.parent_id
            return arc, beat

        scene_inputs: list[ManuscriptSceneInput] = []
        for idx, scene in enumerate(ordered_scenes, start=1):
            arc, beat = _ancestors(scene)
            pov_id = next(iter(scene.refs_as("point_of_view")), None)
            pov_name = entity_names.get(pov_id, pov_id) if pov_id else None
            source_id = manuscripts.get(scene.id)
            version_id: str | None = None
            raw_content = ""
            if source_id:
                try:
                    _, current, _ = await self._sources.version(workspace_id, project_id, source_id)
                    version_id = current.id
                    raw_content = current.content or ""
                except NotFoundError:
                    raw_content = ""
            scene_inputs.append(
                ManuscriptSceneInput(
                    plan_id=scene.id,
                    scene_number=idx,
                    title=scene.title,
                    arc_id=arc.id if arc else None,
                    arc_title=arc.title if arc else None,
                    beat_id=beat.id if beat else None,
                    beat_title=beat.title if beat else None,
                    pov_name=pov_name,
                    source_id=source_id,
                    version_id=version_id,
                    raw_content=raw_content,
                )
            )

        resolved_title = (title or "").strip() or await self._default_title(
            scope, workspace_id, project_id, plan_items
        )
        return compile_manuscript(
            scene_inputs,
            front_matter=FrontMatter(
                title=resolved_title,
                subtitle=subtitle.strip(),
                author_name=author_name.strip(),
                epigraph=epigraph.strip(),
            ),
            branch_id=branch_id,
            grouping=grouping,
            tk_mode=tk_mode,
            scene_break=scene_break,
            include_unwritten=include_unwritten,
        )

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

        if export_format == "markdown":
            payload = export_markdown(compiled)
        elif export_format == "docx":
            payload = export_docx(compiled, preset="clean")
        elif export_format == "docx_manuscript":
            payload = export_docx(compiled, preset="shunn")
        elif export_format == "epub":
            payload = export_epub(compiled)
        elif export_format == "latex":
            payload = export_latex(compiled, document_class=latex_class)
        else:
            raise ValidationError(f"Unsupported export format: {export_format}")

        filename = safe_export_filename(compiled.front_matter.title, export_format)
        return payload, MIME_TYPES[export_format], filename


__all__ = ["ManuscriptService"]
