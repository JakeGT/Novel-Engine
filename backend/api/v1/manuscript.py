"""HTTP endpoints for Continuous Manuscript Reader & Multi-Format Book Export (ADR-031, WRT-006)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from backend.api.auth import get_project_scope, require_project_read_csrf
from backend.api.dependencies import get_container
from backend.container import Container
from backend.domain.identity import AccessScope
from backend.domain.manuscript import (
    ChapterGrouping,
    ExportFormat,
    LatexDocClass,
    TkExportMode,
)
from backend.services.manuscript_service import ManuscriptService

router = APIRouter(prefix="/projects/{project_id}", tags=["manuscript"])


def get_manuscript_service(container: Container = Depends(get_container)) -> ManuscriptService:
    return container.manuscript_service  # type: ignore[no-any-return]


class ManuscriptTkModel(BaseModel):
    start: int
    end: int
    line_number: int
    raw: str
    note: str
    snippet: str


class ManuscriptSceneModel(BaseModel):
    plan_id: str
    scene_number: int
    title: str
    arc_title: str | None = None
    beat_title: str | None = None
    pov_name: str | None = None
    source_id: str | None = None
    version_id: str | None = None
    plain_prose: str
    paragraphs: list[str] = Field(default_factory=list)
    words: int
    tk_markers: list[ManuscriptTkModel] = Field(default_factory=list)


class ManuscriptChapterModel(BaseModel):
    number: int
    title: str
    part_title: str | None = None
    words: int
    scenes: list[ManuscriptSceneModel] = Field(default_factory=list)


class ManuscriptResponse(BaseModel):
    title: str
    subtitle: str = ""
    author_name: str = ""
    branch_id: str | None = None
    grouping: ChapterGrouping
    scene_break: str
    total_scenes: int
    written_scenes: int
    total_words: int
    tk_count: int
    chapters: list[ManuscriptChapterModel] = Field(default_factory=list)


class ExportManuscriptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    format: ExportFormat = "markdown"
    grouping: ChapterGrouping = "beats_as_chapters"
    tk_mode: TkExportMode = "keep"
    scene_break: str = Field(default="* * *", max_length=12)
    title: str | None = Field(default=None, max_length=200)
    subtitle: str = Field(default="", max_length=240)
    author_name: str = Field(default="", max_length=160)
    epigraph: str = Field(default="", max_length=800)
    latex_class: LatexDocClass = "book"


@router.get("/manuscript", response_model=ManuscriptResponse)
async def get_manuscript(
    project_id: str,
    grouping: ChapterGrouping = Query(default="beats_as_chapters"),
    scene_break: str = Query(default="* * *", max_length=12),
    scope: AccessScope = Depends(get_project_scope),
    service: ManuscriptService = Depends(get_manuscript_service),
) -> ManuscriptResponse:
    compiled = await service.compile(
        scope,
        scope.workspace_id or "",
        project_id,
        grouping=grouping,
        scene_break=scene_break,
    )
    return ManuscriptResponse(
        title=compiled.front_matter.title,
        subtitle=compiled.front_matter.subtitle,
        author_name=compiled.front_matter.author_name,
        branch_id=compiled.branch_id,
        grouping=compiled.grouping,
        scene_break=compiled.scene_break,
        total_scenes=compiled.total_scenes,
        written_scenes=compiled.written_scenes,
        total_words=compiled.total_words,
        tk_count=compiled.tk_count,
        chapters=[
            ManuscriptChapterModel(
                number=ch.number,
                title=ch.title,
                part_title=ch.part_title,
                words=ch.words,
                scenes=[
                    ManuscriptSceneModel(
                        plan_id=sc.plan_id,
                        scene_number=sc.scene_number,
                        title=sc.title,
                        arc_title=sc.arc_title,
                        beat_title=sc.beat_title,
                        pov_name=sc.pov_name,
                        source_id=sc.source_id,
                        version_id=sc.version_id,
                        plain_prose=sc.plain_prose,
                        paragraphs=list(sc.paragraphs),
                        words=sc.words,
                        tk_markers=[
                            ManuscriptTkModel(
                                start=m.start,
                                end=m.end,
                                line_number=m.line_number,
                                raw=m.raw,
                                note=m.note,
                                snippet=m.snippet,
                            )
                            for m in sc.tk_markers
                        ],
                    )
                    for sc in ch.scenes
                ],
            )
            for ch in compiled.chapters
        ],
    )


@router.post(
    "/manuscript/export",
    responses={
        200: {
            "description": "Compiled manuscript download in Markdown, DOCX, EPUB 3, or LaTeX",
            "content": {"application/octet-stream": {}},
        }
    },
)
async def export_manuscript(
    project_id: str,
    body: ExportManuscriptRequest,
    scope: AccessScope = Depends(require_project_read_csrf),
    service: ManuscriptService = Depends(get_manuscript_service),
) -> Response:
    payload, media_type, filename = await service.export(
        scope,
        scope.workspace_id or "",
        project_id,
        export_format=body.format,
        grouping=body.grouping,
        tk_mode=body.tk_mode,
        scene_break=body.scene_break,
        title=body.title,
        subtitle=body.subtitle,
        author_name=body.author_name,
        epigraph=body.epigraph,
        latex_class=body.latex_class,
    )
    return Response(
        content=payload,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Content-Type-Options": "nosniff",
        },
    )
