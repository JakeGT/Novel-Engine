"""Application workflow for Real-World Research & Parallel Worldbuilding (ADR-032, WLD-001)."""

from __future__ import annotations

import json
import logging
import math
import re
from dataclasses import dataclass, replace
from typing import Any

from backend.adapters.system import uuid7
from backend.domain.ai_routing import ModelRole
from backend.domain.branching import working_in
from backend.domain.canon.assertions import FactVisibility
from backend.domain.canon.ids import format_canon_id
from backend.domain.canon.propositions import EntityRefObject, Proposition
from backend.domain.continuity import HowLong, TravelTime
from backend.domain.delegation import VIA_WEB
from backend.domain.errors import CapabilityUnavailableError, NotFoundError, ValidationError
from backend.domain.identity import AccessScope, utcnow
from backend.domain.jobs import Job, JobCancelled
from backend.domain.operations import AssertFactOp, CanonOperation, CreateEntityOp, CreateEventOp
from backend.domain.prompts import prompt_version
from backend.domain.research import validate_research_query
from backend.domain.tenancy import Permission
from backend.domain.tk_markers import strip_story_marks
from backend.domain.usage_controls import NeedsConfirmation
from backend.domain.visuals import ThemeId, VisualStyle
from backend.domain.world_research import (
    MAX_EXCERPT_CHARS,
    MAX_MANUAL_EXCERPTS,
    WORLD_RESEARCH_JOB,
    AnachronismCheckReport,
    DossierCitation,
    DossierCultureNote,
    DossierDistance,
    DossierEvent,
    DossierFaction,
    DossierPlace,
    DossierStatus,
    ManualExcerpt,
    ParallelismMode,
    ResearchEffort,
    SourceReliabilityTier,
    SynthesizedWorldDossier,
    VisualCues,
    WorldDossierContent,
    WorldParallelMapping,
    WorldResearchDossier,
    build_drilldown_query,
    estimate_travel_duration,
    haversine_km,
    normalize_coordinates,
    slug_key,
    world_research_anachronism_messages,
    world_research_dossier_messages,
)
from backend.services.job_runner import JobContext, JobSubmission, request_fingerprint
from backend.services.provider_route import resolve_provider
from backend.services.send_preview import ask_before_sending, with_preview

logger = logging.getLogger(__name__)

_EFFORT_BUDGETS: dict[ResearchEffort, dict[str, int]] = {
    ResearchEffort.QUICK: {
        "prompt_tokens": 1800,
        "completion_tokens": 1400,
        "web_queries": 0,
        "page_fetches": 0,
        "landmark_limit": 8,
    },
    ResearchEffort.STANDARD: {
        "prompt_tokens": 3400,
        "completion_tokens": 2000,
        "web_queries": 2,
        "page_fetches": 2,
        "landmark_limit": 12,
    },
    ResearchEffort.DEEP: {
        "prompt_tokens": 5800,
        "completion_tokens": 2800,
        "web_queries": 4,
        "page_fetches": 4,
        "landmark_limit": 16,
    },
}


@dataclass(frozen=True)
class WorldResearchEstimate:
    anchor_query: str
    parallelism_mode: ParallelismMode
    effort: ResearchEffort
    open_data_calls: int
    web_search_queries: int
    page_fetches: int
    byok_search_active: bool
    prompt_tokens: int
    completion_tokens: int
    notices: tuple[str, ...] = ()
    sending: Any = None

    @property
    def total(self) -> int:
        return self.prompt_tokens + self.completion_tokens


@dataclass(frozen=True)
class SeedReviewResult:
    dossier_id: str
    proposal_id: str
    via: str
    status: str
    operations_count: int
    notes_saved: int
    mappings_saved: int
    travel_times_applied: int
    suggested_travel_times: tuple[dict[str, Any], ...]


@dataclass(frozen=True)
class SeedVisualsResult:
    dossier_id: str
    style: VisualStyle
    prompt_seeds: tuple[str, ...]


def _scrub_real_names(text: str, real_names: list[str]) -> str:
    """Defense-in-depth scrub preventing real-world names from entering fictionalized canon attributes."""
    out = text
    for name in sorted(real_names, key=len, reverse=True):
        clean = name.strip()
        if len(clean) >= 4:
            out = re.sub(rf"\b{re.escape(clean)}\b", "the city", out, flags=re.IGNORECASE)
    return out


def _clean_manual_excerpts(raw: list[dict[str, Any]] | list[ManualExcerpt]) -> list[ManualExcerpt]:
    cleaned: list[ManualExcerpt] = []
    for item in raw[:MAX_MANUAL_EXCERPTS]:
        if isinstance(item, ManualExcerpt):
            content = item.content.strip()[:MAX_EXCERPT_CHARS]
            if not content:
                continue
            cleaned.append(
                ManualExcerpt(
                    id=item.id or f"mex_{uuid7()}",
                    title=item.title.strip()[:200] or "Author excerpt",
                    source_label=item.source_label.strip()[:120] or "author excerpt",
                    content=content,
                )
            )
        elif isinstance(item, dict):
            content = str(item.get("content") or "").strip()[:MAX_EXCERPT_CHARS]
            if not content:
                continue
            cleaned.append(
                ManualExcerpt(
                    id=str(item.get("id") or f"mex_{uuid7()}"),
                    title=str(item.get("title") or "Author excerpt").strip()[:200],
                    source_label=str(item.get("source_label") or "author excerpt").strip()[:120],
                    content=content,
                )
            )
    return cleaned


class WorldResearchService:
    def __init__(
        self,
        *,
        store: Any,
        open_data: Any,
        research: Any,
        reader: Any,
        journal: Any,
        mutations: Any,
        runner: Any,
        ai: Any,
        story_time: Any = None,
        visuals: Any = None,
        studio_store: Any = None,
        sources: Any = None,
        settings: Any = None,
        credentials: Any = None,
        usage: Any = None,
        controls: Any = None,
        previews: Any = None,
        tenancy: Any = None,
        model: str = "",
        local_mode: bool = False,
    ) -> None:
        self._store = store
        self._open_data = open_data
        self._research = research
        self._reader = reader
        self._journal = journal
        self._mutations = mutations
        self._runner = runner
        self._ai = ai
        self._story_time = story_time
        self._visuals = visuals
        self._studio_store = studio_store
        self._sources = sources
        self._settings = settings
        self._credentials = credentials
        self._usage = usage
        self._controls = controls
        self._previews = previews
        self._tenancy = tenancy
        self._model = model
        self._local_mode = local_mode

    def register_jobs(self) -> None:
        if self._runner is not None:
            self._runner.register(WORLD_RESEARCH_JOB, self.run, keeps_partial=True)

    async def _authorize(
        self, scope: AccessScope, workspace_id: str, project_id: str, permission: Permission
    ) -> None:
        if self._local_mode or self._tenancy is None:
            return
        await self._tenancy.require_project(scope, workspace_id, project_id, permission)

    async def _branch_id(self, workspace_id: str, project_id: str) -> str | None:
        if self._journal is None:
            return None
        branch = await self._journal.working_branch(
            workspace_id=workspace_id, project_id=project_id
        )
        return None if branch.is_root else str(branch.id)

    async def _require_enabled(
        self, scope: AccessScope, workspace_id: str, project_id: str
    ) -> None:
        if self._research is None:
            raise CapabilityUnavailableError("Web research is not configured.")
        enabled = await self._research.project_enabled(scope, workspace_id, project_id)
        if not enabled:
            raise CapabilityUnavailableError(
                "Web research is turned off for this story. Turn it on in Research settings first."
            )

    async def _forbidden_story_terms(self, workspace_id: str, project_id: str) -> list[str]:
        """Collect canon names and secret phrases that must never leave in outbound drill-down queries."""
        terms: list[str] = []
        if self._reader is None:
            return terms
        try:
            entities = await self._reader.list_entities(
                workspace_id=workspace_id, project_id=project_id, limit=250
            )
            for ent in entities:
                if ent.name:
                    terms.append(str(ent.name))
                for alias in getattr(ent, "aliases", ()) or ():
                    if alias:
                        terms.append(str(alias))
            facts = await self._reader.list_facts(
                workspace_id=workspace_id, project_id=project_id, limit=250
            )
            for fact in facts:
                if getattr(fact, "visibility", None) is FactVisibility.SECRET:
                    obj = fact.proposition.object
                    val = getattr(obj, "value", None)
                    if isinstance(val, str) and val.strip():
                        terms.append(val.strip())
        except Exception:
            logger.debug("world_research: could not read forbidden terms", exc_info=True)
        return terms

    async def _resolve_anchor_for_request(
        self,
        workspace_id: str,
        project_id: str,
        branch_id: str | None,
        *,
        anchor_query: str,
        drill_down_entity_id: str | None,
        focus: str = "",
    ) -> tuple[str, WorldParallelMapping | None]:
        if drill_down_entity_id:
            mapping = await self._store.get_mapping_by_entity(
                workspace_id, project_id, drill_down_entity_id, branch_id=branch_id
            )
            if mapping is None:
                raise NotFoundError("No real-world parallel mapping was found for that entry.")
            forbidden = await self._forbidden_story_terms(workspace_id, project_id)
            forbidden.append(mapping.fictional_name)
            safe_query = build_drilldown_query(
                mapping.real_world_name,
                focus or anchor_query,
                forbidden_terms=forbidden,
            )
            return safe_query, mapping
        clean = validate_research_query(anchor_query)
        return clean, None

    async def estimate(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        *,
        anchor_query: str,
        parallelism_mode: ParallelismMode = ParallelismMode.FICTIONAL_PARALLEL,
        effort: ResearchEffort = ResearchEffort.QUICK,
        drill_down_entity_id: str | None = None,
        focus: str = "",
        manual_excerpts: list[dict[str, Any]] | None = None,
    ) -> WorldResearchEstimate:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_READ)
        branch_id = await self._branch_id(workspace_id, project_id)
        safe_anchor, _ = await self._resolve_anchor_for_request(
            workspace_id,
            project_id,
            branch_id,
            anchor_query=anchor_query,
            drill_down_entity_id=drill_down_entity_id,
            focus=focus,
        )
        budget = _EFFORT_BUDGETS[effort]
        byok_active = (
            await self._research.is_active_for(workspace_id, project_id)
            if self._research is not None
            else False
        )
        notices: list[str] = []
        web_queries = budget["web_queries"] if byok_active else 0
        page_fetches = budget["page_fetches"] if byok_active else 0
        if effort is not ResearchEffort.QUICK and not byok_active:
            notices.append(
                "No web search key is configured yet; this run will use open geographic and "
                "encyclopedic data plus any pasted excerpts."
            )
        extra_excerpt_tokens = sum(
            math.ceil(len(e.content.split()) * 4 / 3)
            for e in _clean_manual_excerpts(manual_excerpts or [])
        )
        prompt_tokens = budget["prompt_tokens"] + extra_excerpt_tokens
        completion_tokens = budget["completion_tokens"]
        sending = None
        if self._previews is not None:
            from backend.domain.context_parts import MediaLimits

            sending = await self._previews.preview(
                scope,
                workspace_id,
                words=int(prompt_tokens * 0.75),
                estimated_tokens=prompt_tokens + completion_tokens,
                media=[],
                limits=MediaLimits(),
                role="agent",
                project_id=project_id,
            )
        return WorldResearchEstimate(
            anchor_query=safe_anchor,
            parallelism_mode=parallelism_mode,
            effort=effort,
            open_data_calls=3,
            web_search_queries=web_queries,
            page_fetches=page_fetches,
            byok_search_active=byok_active,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            notices=tuple(notices),
            sending=sending,
        )

    async def start_dossier(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        *,
        anchor_query: str,
        era_genre_brief: str = "",
        parallelism_mode: ParallelismMode = ParallelismMode.FICTIONAL_PARALLEL,
        effort: ResearchEffort = ResearchEffort.QUICK,
        drill_down_entity_id: str | None = None,
        focus: str = "",
        travel_mode: str = "walking",
        manual_excerpts: list[dict[str, Any]] | None = None,
        confirmed_tokens: int | None = None,
        idempotency_key: str = "",
    ) -> tuple[WorldResearchDossier, Job]:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_WRITE)
        await self._require_enabled(scope, workspace_id, project_id)
        if self._ai is None or self._runner is None:
            raise ValidationError("World research background jobs are not configured.")

        branch_id = await self._branch_id(workspace_id, project_id)
        fingerprint = request_fingerprint(
            branch_id=branch_id,
            anchor_query=anchor_query,
            era_genre_brief=era_genre_brief,
            parallelism_mode=parallelism_mode,
            effort=effort,
            drill_down_entity_id=drill_down_entity_id,
            focus=focus,
            travel_mode=travel_mode,
            manual_excerpts=manual_excerpts or [],
        )
        if idempotency_key:
            existing = await self._runner.matching_job(
                scope,
                workspace_id,
                project_id,
                idempotency_key,
                kind=WORLD_RESEARCH_JOB,
                fingerprint=fingerprint,
            )
            if existing:
                original = await self._dossier_for_branch(
                    workspace_id, project_id, existing.payload["dossier_id"]
                )
                return original, existing
        safe_anchor, mapping = await self._resolve_anchor_for_request(
            workspace_id,
            project_id,
            branch_id,
            anchor_query=anchor_query,
            drill_down_entity_id=drill_down_entity_id,
            focus=focus,
        )
        est = await self.estimate(
            scope,
            workspace_id,
            project_id,
            anchor_query=anchor_query,
            parallelism_mode=parallelism_mode,
            effort=effort,
            drill_down_entity_id=drill_down_entity_id,
            focus=focus,
            manual_excerpts=manual_excerpts,
        )
        doing = f"Researching real-world dossier for {safe_anchor}"
        if self._controls is not None:
            try:
                await self._controls.confirm(
                    workspace_id,
                    project_id,
                    estimated_tokens=est.total,
                    confirmed_tokens=confirmed_tokens,
                    doing=doing,
                )
            except NeedsConfirmation as asked:
                raise with_preview(asked, est.sending) from None
        if est.sending is not None:
            ask_before_sending(
                est.sending,
                estimated_tokens=est.total,
                confirmed_tokens=confirmed_tokens,
                threshold=None,
                doing=doing,
            )
        if self._usage is not None:
            await self._usage.ensure_within_limits(
                workspace_id=workspace_id,
                actor_user_id=scope.actor_user_id,
                estimated_tokens=est.total,
            )

        cleaned_excerpts = _clean_manual_excerpts(manual_excerpts or [])
        dossier_id = f"wrd_{uuid7()}"
        now = utcnow()
        dossier = WorldResearchDossier(
            workspace_id=workspace_id,
            project_id=project_id,
            id=dossier_id,
            branch_id=branch_id,
            anchor_query=safe_anchor,
            era_genre_brief=era_genre_brief.strip()[:500],
            parallelism_mode=parallelism_mode,
            effort=effort,
            status=DossierStatus.QUEUED,
            drill_down_entity_id=mapping.canon_entity_id if mapping else None,
            job_id=None,
            proposal_id=None,
            content=WorldDossierContent(
                manual_excerpts=cleaned_excerpts,
                notices=list(est.notices),
            ),
            created_by=scope.actor_user_id,
            created_at=now,
            updated_at=now,
        )
        await self._store.save_dossier(dossier)

        job: Job = await self._runner.submit(
            scope,
            workspace_id,
            project_id,
            JobSubmission(
                kind=WORLD_RESEARCH_JOB,
                payload={
                    "request_fingerprint": fingerprint,
                    "dossier_id": dossier_id,
                    "branch_id": branch_id,
                    "anchor_query": safe_anchor,
                    "era_genre_brief": dossier.era_genre_brief,
                    "parallelism_mode": parallelism_mode.value,
                    "effort": effort.value,
                    "travel_mode": travel_mode,
                    "drill_down_entity_id": dossier.drill_down_entity_id,
                    "estimated_tokens": est.total,
                },
                idempotency_key=idempotency_key,
            ),
        )
        dossier = replace(dossier, job_id=job.id, updated_at=utcnow())
        await self._store.save_dossier(dossier)
        return dossier, job

    async def run(self, ctx: JobContext) -> dict[str, Any]:
        """Execute bounded multi-source world research and synthesize a cited World Dossier."""
        payload = ctx.job.payload
        workspace_id = ctx.job.workspace_id
        project_id = ctx.job.project_id
        dossier_id = str(payload["dossier_id"])
        branch_id: str | None = payload.get("branch_id")
        anchor_query = str(payload["anchor_query"])
        era_genre_brief = str(payload.get("era_genre_brief") or "")
        parallelism_mode = ParallelismMode(payload.get("parallelism_mode", "fictional_parallel"))
        effort = ResearchEffort(payload.get("effort", "quick"))
        travel_mode = str(payload.get("travel_mode") or "walking")
        budget = _EFFORT_BUDGETS[effort]

        dossier = await self._dossier_for_branch(workspace_id, project_id, dossier_id)
        dossier = replace(dossier, status=DossierStatus.RUNNING, updated_at=utcnow())
        await self._store.save_dossier(dossier)

        citations: list[DossierCitation] = []
        seen_urls: set[str] = set()
        notices: list[str] = list(dossier.content.notices)

        def _add_citation(
            url: str, title: str, provider: str, tier: SourceReliabilityTier, excerpt: str = ""
        ) -> None:
            clean_url = url.strip()
            if not clean_url or clean_url in seen_urls:
                return
            seen_urls.add(clean_url)
            citations.append(
                DossierCitation(
                    url=clean_url,
                    title=title.strip()[:300] or clean_url,
                    provider=provider,
                    reliability_tier=tier,
                    excerpt=excerpt.strip()[:1000],
                )
            )

        try:
            # Step 1: Structured open data (Nominatim + Wikipedia + Overpass)
            await ctx.step("Looking up geography and open encyclopedic data", 15)
            geo_matches = (
                await self._open_data.lookup_place(anchor_query, limit=3)
                if self._open_data is not None
                else []
            )
            primary_geo = geo_matches[0] if geo_matches else None
            if primary_geo is not None:
                _add_citation(
                    primary_geo.url,
                    f"OpenStreetMap: {primary_geo.display_name}",
                    "openstreetmap",
                    SourceReliabilityTier.GAZETTEER,
                    primary_geo.summary,
                )

            wiki = (
                await self._open_data.wikipedia_summary(
                    primary_geo.name if primary_geo is not None else anchor_query
                )
                if self._open_data is not None
                else None
            )
            if wiki is not None:
                _add_citation(
                    wiki.url,
                    f"Wikipedia: {wiki.title}",
                    "wikipedia",
                    SourceReliabilityTier.HISTORICAL,
                    wiki.extract[:600],
                )

            landmarks = (
                await self._open_data.overpass_landmarks(
                    primary_geo.lat,
                    primary_geo.lon,
                    limit=budget["landmark_limit"],
                )
                if (self._open_data is not None and primary_geo is not None)
                else []
            )
            for lm in landmarks:
                _add_citation(
                    lm.url,
                    f"OpenStreetMap: {lm.name}",
                    "openstreetmap",
                    SourceReliabilityTier.GAZETTEER,
                    lm.description,
                )

            # Step 2: Optional BYOK web search & public-forum distillation (standard & deep)
            web_excerpts: list[str] = []
            if (
                effort in (ResearchEffort.STANDARD, ResearchEffort.DEEP)
                and self._research is not None
            ):
                byok_active = await self._research.is_active_for(workspace_id, project_id)
                if byok_active:
                    await ctx.step("Searching heritage archives and public discussions", 42)
                    base_name = primary_geo.name if primary_geo is not None else anchor_query
                    queries: list[tuple[str, SourceReliabilityTier]] = [
                        (
                            f"{base_name} historic districts architecture",
                            SourceReliabilityTier.HISTORICAL,
                        ),
                        (
                            f"{base_name} local atmosphere neighbourhoods",
                            SourceReliabilityTier.LOCAL_LORE,
                        ),
                    ]
                    if effort is ResearchEffort.DEEP:
                        queries.extend(
                            [
                                (
                                    f"{base_name} history guilds trade rivalries",
                                    SourceReliabilityTier.HISTORICAL,
                                ),
                                (
                                    f"site:reddit.com {base_name} local slang culture",
                                    SourceReliabilityTier.LOCAL_LORE,
                                ),
                            ]
                        )
                    fetches_left = budget["page_fetches"]
                    for q_text, tier in queries[: budget["web_queries"]]:
                        try:
                            clean_q = validate_research_query(q_text[:180])
                            hits = await self._research.search(
                                ctx.scope, workspace_id, project_id, clean_q, limit=3
                            )
                        except (CapabilityUnavailableError, ValidationError):
                            continue
                        for hit in hits[:2]:
                            _add_citation(
                                hit.url,
                                hit.title,
                                hit.provider or "web_search",
                                tier,
                                hit.snippet,
                            )
                            web_excerpts.append(
                                f"[{tier.value}] {hit.title} ({hit.url})\n{hit.snippet}"
                            )
                            if fetches_left > 0 and hit.url:
                                fetches_left -= 1
                                try:
                                    page = await self._research.fetch_page(
                                        ctx.scope, workspace_id, project_id, hit.url
                                    )
                                    web_excerpts.append(
                                        f"[{tier.value}] {page.title} ({page.url})\n{page.excerpt[:1500]}"
                                    )
                                except (CapabilityUnavailableError, ValidationError):
                                    pass
                elif not any("No web search key" in n for n in notices):
                    notices.append(
                        "No web search key is configured yet; built dossier from open data and pasted excerpts."
                    )

            # Step 3: Synthesize structured dossier via ModelRole.AGENT
            await ctx.step("Synthesizing cited World Dossier", 70)
            existing_mappings = await self._store.list_mappings(
                workspace_id, project_id, branch_id=branch_id
            )
            existing_summary = "\n".join(
                f"- {m.real_world_name} -> {m.fictional_name} ({m.real_world_kind})"
                for m in existing_mappings[:30]
            )
            open_data_payload = {
                "anchor": (
                    {
                        "name": primary_geo.name,
                        "display_name": primary_geo.display_name,
                        "kind": primary_geo.kind,
                        "lat": primary_geo.lat,
                        "lon": primary_geo.lon,
                        "osm_id": primary_geo.osm_id,
                        "wikidata_id": primary_geo.wikidata_id,
                        "url": primary_geo.url,
                    }
                    if primary_geo is not None
                    else {"name": anchor_query}
                ),
                "wikipedia": (
                    {
                        "title": wiki.title,
                        "description": wiki.description,
                        "extract": wiki.extract,
                        "url": wiki.url,
                        "wikidata_id": wiki.wikidata_id,
                    }
                    if wiki is not None
                    else None
                ),
                "landmarks": [
                    {
                        "name": lm.name,
                        "kind": lm.kind,
                        "lat": lm.lat,
                        "lon": lm.lon,
                        "osm_id": lm.osm_id,
                        "wikidata_id": lm.wikidata_id,
                        "url": lm.url,
                        "description": lm.description,
                    }
                    for lm in landmarks
                ],
            }
            manual_texts = [
                f"[local_lore] {ex.title} ({ex.source_label}):\n{ex.content}"
                for ex in dossier.content.manual_excerpts
            ]
            msgs = world_research_dossier_messages(
                anchor_query=anchor_query,
                era_genre_brief=era_genre_brief,
                parallelism_mode=parallelism_mode,
                effort=effort,
                open_data_json=json.dumps(open_data_payload, ensure_ascii=False),
                web_excerpts=web_excerpts,
                manual_excerpts=manual_texts,
                existing_mappings_summary=existing_summary,
            )
            est_tokens = int(payload.get("estimated_tokens") or 3000)
            _, api_key, base_url, sink = await resolve_provider(
                settings=self._settings,
                credentials=self._credentials,
                usage=self._usage,
                scope=ctx.scope,
                estimated_tokens=est_tokens,
                role=ModelRole.AGENT,
            )
            async with ctx.holding():
                res = await self._ai.generate_structured(
                    messages=msgs,
                    response_format=SynthesizedWorldDossier,
                    model=self._model,
                    api_key=api_key,
                    base_url=base_url,
                )
            await sink(res.usage, res.model)
            await ctx.used(
                res.usage.prompt_tokens,
                res.usage.completion_tokens,
                res.usage.cached_prompt_tokens,
            )
            synthesized: SynthesizedWorldDossier = res.parsed

            # Step 4: Merge open-data coordinates, normalize map positions, compute HowLong distances
            await ctx.step("Computing map coordinates and travel times", 90)
            story_unit = "hour"
            if self._story_time is not None:
                try:
                    story_unit = await self._story_time.unit(workspace_id, project_id)
                except Exception:
                    story_unit = "hour"

            content = self._assemble_dossier_content(
                dossier=dossier,
                primary_geo=primary_geo,
                wiki=wiki,
                landmarks=landmarks,
                synthesized=synthesized,
                citations=citations,
                notices=notices,
                travel_mode=travel_mode,
                story_unit=story_unit,
            )
            finished = replace(
                dossier,
                status=DossierStatus.DRAFT,
                content=content,
                updated_at=utcnow(),
            )
            await self._store.save_dossier(finished)
            return {
                "dossier_id": dossier_id,
                "places": len(content.places),
                "factions": len(content.factions),
                "events": len(content.events),
                "distances": len(content.distances),
                "citations": len(content.citations),
                "prompt_version": prompt_version("world-research-dossier"),
            }
        except JobCancelled:
            cancelled = replace(dossier, status=DossierStatus.CANCELLED, updated_at=utcnow())
            await self._store.save_dossier(cancelled)
            raise
        except Exception:
            failed = replace(dossier, status=DossierStatus.FAILED, updated_at=utcnow())
            await self._store.save_dossier(failed)
            raise

    def _assemble_dossier_content(
        self,
        *,
        dossier: WorldResearchDossier,
        primary_geo: Any,
        wiki: Any,
        landmarks: list[Any],
        synthesized: SynthesizedWorldDossier,
        citations: list[DossierCitation],
        notices: list[str],
        travel_mode: str,
        story_unit: str,
    ) -> WorldDossierContent:
        geo_by_name: dict[str, Any] = {}
        if primary_geo is not None:
            geo_by_name[primary_geo.name.lower()] = primary_geo
        for lm in landmarks:
            geo_by_name[lm.name.lower()] = lm

        places: list[DossierPlace] = []
        used_keys: set[str] = set()

        def _unique_key(raw: str, fallback: str) -> str:
            base = slug_key(raw, fallback)
            k = base
            i = 2
            while k in used_keys:
                k = f"{base}_{i}"
                i += 1
            used_keys.add(k)
            return k

        for sp in synthesized.places:
            real_name = sp.real_world_name.strip()
            if not real_name:
                continue
            fictional_name = (
                real_name
                if dossier.parallelism_mode is ParallelismMode.REAL_WORLD
                else (sp.fictional_name.strip() or real_name)
            )
            geo = geo_by_name.get(real_name.lower())
            key = _unique_key(sp.key or fictional_name, "place")
            urls = list(sp.source_urls)
            geo_url = getattr(geo, "url", None) if geo is not None else None
            if isinstance(geo_url, str) and geo_url and geo_url not in urls:
                urls.append(geo_url)
            places.append(
                DossierPlace(
                    key=key,
                    real_world_name=real_name,
                    fictional_name=fictional_name,
                    kind=sp.kind or (getattr(geo, "kind", "district") if geo else "district"),
                    entity_type="Location",
                    summary=sp.summary.strip(),
                    atmosphere=sp.atmosphere.strip(),
                    architecture=sp.architecture.strip(),
                    osm_id=getattr(geo, "osm_id", None) if geo else None,
                    wikidata_id=getattr(geo, "wikidata_id", None) if geo else None,
                    lat=getattr(geo, "lat", None) if geo else None,
                    lon=getattr(geo, "lon", None) if geo else None,
                    reliability_tier=sp.reliability_tier,
                    source_urls=urls[:8],
                    adaptation_notes=sp.adaptation_notes.strip(),
                    selected=True,
                )
            )

        # Backfill open-data landmarks if the model returned none or omitted key geo anchors
        known_real = {p.real_world_name.lower() for p in places}
        for lm in landmarks:
            if lm.name.lower() in known_real:
                continue
            key = _unique_key(lm.name, "landmark")
            fictional = (
                lm.name
                if dossier.parallelism_mode is ParallelismMode.REAL_WORLD
                else f"{lm.name} Analogue"
            )
            places.append(
                DossierPlace(
                    key=key,
                    real_world_name=lm.name,
                    fictional_name=fictional,
                    kind=lm.kind,
                    entity_type="Location",
                    summary=lm.description or f"{lm.kind.title()} near {dossier.anchor_query}.",
                    osm_id=lm.osm_id,
                    wikidata_id=lm.wikidata_id,
                    lat=lm.lat,
                    lon=lm.lon,
                    reliability_tier=SourceReliabilityTier.GAZETTEER,
                    source_urls=[lm.url] if lm.url else [],
                    selected=True,
                )
            )
            known_real.add(lm.name.lower())

        # Normalize schematic map coordinates
        coord_points = [
            (p.key, p.lat, p.lon) for p in places if p.lat is not None and p.lon is not None
        ]
        normalized = normalize_coordinates(
            coord_points,
            parallelism_mode=dossier.parallelism_mode,
            jitter_seed=f"{dossier.project_id}:{dossier.id}",
        )
        for p in places:
            if p.key in normalized:
                p.norm_x, p.norm_y = normalized[p.key]

        # Compute pairwise HowLong distances among top geolocated places (bounded graph)
        geo_places = [p for p in places if p.lat is not None and p.lon is not None][:8]
        distances: list[DossierDistance] = []
        for idx, a in enumerate(geo_places):
            for b in geo_places[idx + 1 :]:
                assert a.lat is not None and a.lon is not None
                assert b.lat is not None and b.lon is not None
                km = haversine_km(a.lat, a.lon, b.lat, b.lon)
                mins, amount = estimate_travel_duration(km, mode=travel_mode, story_unit=story_unit)
                distances.append(
                    DossierDistance(
                        from_key=a.key,
                        to_key=b.key,
                        distance_km=km,
                        mode=travel_mode,
                        estimated_minutes=mins,
                        story_amount=amount,
                        story_unit=story_unit,
                        reliability_tier=SourceReliabilityTier.GAZETTEER,
                        selected=True,
                    )
                )

        factions: list[DossierFaction] = []
        for sf in synthesized.factions:
            real_name = sf.real_world_name.strip()
            if not real_name:
                continue
            fictional_name = (
                real_name
                if dossier.parallelism_mode is ParallelismMode.REAL_WORLD
                else (sf.fictional_name.strip() or real_name)
            )
            factions.append(
                DossierFaction(
                    key=_unique_key(sf.key or fictional_name, "faction"),
                    real_world_name=real_name,
                    fictional_name=fictional_name,
                    kind=sf.kind or "institution",
                    summary=sf.summary.strip(),
                    home_place_key=sf.home_place_key,
                    reliability_tier=sf.reliability_tier,
                    source_urls=list(sf.source_urls)[:8],
                    adaptation_notes=sf.adaptation_notes.strip(),
                    selected=True,
                )
            )

        events: list[DossierEvent] = []
        for se in synthesized.events:
            real_name = se.real_world_name.strip()
            if not real_name:
                continue
            fictional_name = (
                real_name
                if dossier.parallelism_mode is ParallelismMode.REAL_WORLD
                else (se.fictional_name.strip() or real_name)
            )
            events.append(
                DossierEvent(
                    key=_unique_key(se.key or fictional_name, "event"),
                    real_world_name=real_name,
                    fictional_name=fictional_name,
                    era_label=se.era_label.strip(),
                    summary=se.summary.strip(),
                    place_keys=list(se.place_keys)[:8],
                    reliability_tier=se.reliability_tier,
                    source_urls=list(se.source_urls)[:8],
                    selected=True,
                )
            )

        culture_notes: list[DossierCultureNote] = []
        for sc in synthesized.culture_notes:
            if not sc.title.strip():
                continue
            culture_notes.append(
                DossierCultureNote(
                    key=_unique_key(sc.key or sc.title, "note"),
                    title=sc.title.strip(),
                    category=sc.category or "atmosphere",
                    content=sc.content.strip(),
                    reliability_tier=sc.reliability_tier,
                    source_urls=list(sc.source_urls)[:8],
                    selected=True,
                )
            )

        summary = synthesized.summary.strip()
        if not summary:
            if dossier.parallelism_mode is ParallelismMode.REAL_WORLD and wiki is not None:
                summary = wiki.extract[:600]
            else:
                summary = (
                    f"Parallel setting dossier adapted for {dossier.era_genre_brief or 'the story'} "
                    f"with {len(places)} mapped locations and {len(distances)} travel links."
                )

        visual_cues = synthesized.visual_cues
        if not visual_cues.architecture and not visual_cues.prompt_seeds:
            visual_cues = VisualCues(
                architecture="Historic stone, timber-framed, and waterfront civic architecture.",
                climate_and_light="Overcast maritime light, river mist at dawn, wet cobbles.",
                palette_and_materials="Red sandstone, weathered slate, dark oak, lime plaster.",
                avoid_cues="modern neon signage, contemporary cars, plastic billboards",
                prompt_seeds=[
                    f"Establishing landscape of {p.fictional_name}: {p.summary or p.kind}"
                    for p in places[:3]
                ],
            )

        return WorldDossierContent(
            summary=summary,
            places=places,
            factions=factions,
            events=events,
            distances=distances,
            culture_notes=culture_notes,
            citations=citations,
            manual_excerpts=list(dossier.content.manual_excerpts),
            visual_cues=visual_cues,
            notices=notices,
        )

    # ------------------------------------------------------------------ CRUD & Parallel Map

    async def list_dossiers(
        self, scope: AccessScope, workspace_id: str, project_id: str, *, limit: int = 50
    ) -> list[WorldResearchDossier]:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_READ)
        branch_id = await self._branch_id(workspace_id, project_id)
        return await self._store.list_dossiers(  # type: ignore[no-any-return]
            workspace_id, project_id, branch_id=branch_id, limit=limit
        )

    async def _dossier_for_branch(
        self, workspace_id: str, project_id: str, dossier_id: str
    ) -> WorldResearchDossier:
        dossier: WorldResearchDossier | None = await self._store.get_dossier(
            workspace_id, project_id, dossier_id
        )
        if dossier is None or dossier.branch_id != await self._branch_id(workspace_id, project_id):
            raise NotFoundError("World research dossier was not found.")
        return dossier

    async def get_dossier(
        self, scope: AccessScope, workspace_id: str, project_id: str, dossier_id: str
    ) -> WorldResearchDossier:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_READ)
        return await self._dossier_for_branch(workspace_id, project_id, dossier_id)

    async def update_dossier(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        dossier_id: str,
        *,
        era_genre_brief: str | None = None,
        parallelism_mode: ParallelismMode | None = None,
        content: WorldDossierContent | None = None,
        add_manual_excerpts: list[dict[str, Any]] | None = None,
    ) -> WorldResearchDossier:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_WRITE)
        dossier = await self._dossier_for_branch(workspace_id, project_id, dossier_id)
        new_mode = parallelism_mode or dossier.parallelism_mode
        new_content = content if content is not None else dossier.content.model_copy(deep=True)
        if add_manual_excerpts:
            merged = list(new_content.manual_excerpts) + _clean_manual_excerpts(add_manual_excerpts)
            new_content.manual_excerpts = merged[:MAX_MANUAL_EXCERPTS]
        # Re-normalize coordinates if mode changed or any geolocated place lacks norm_x/norm_y
        coord_points = [
            (p.key, p.lat, p.lon)
            for p in new_content.places
            if p.lat is not None and p.lon is not None
        ]
        if coord_points and (
            parallelism_mode is not None
            or any(
                p.norm_x is None or p.norm_y is None
                for p in new_content.places
                if p.lat is not None
            )
        ):
            normalized = normalize_coordinates(
                coord_points,
                parallelism_mode=new_mode,
                jitter_seed=f"{dossier.project_id}:{dossier.id}",
            )
            for p in new_content.places:
                if p.key in normalized:
                    p.norm_x, p.norm_y = normalized[p.key]
        updated = replace(
            dossier,
            era_genre_brief=(
                era_genre_brief.strip()[:500]
                if era_genre_brief is not None
                else dossier.era_genre_brief
            ),
            parallelism_mode=new_mode,
            content=new_content,
            updated_at=utcnow(),
        )
        await self._store.save_dossier(updated)
        return updated

    async def delete_dossier(
        self, scope: AccessScope, workspace_id: str, project_id: str, dossier_id: str
    ) -> None:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_WRITE)
        await self._dossier_for_branch(workspace_id, project_id, dossier_id)
        deleted = await self._store.delete_dossier(workspace_id, project_id, dossier_id)
        if not deleted:
            raise NotFoundError("World research dossier was not found.")

    async def list_parallel_map(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        *,
        dossier_id: str | None = None,
    ) -> list[WorldParallelMapping]:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_READ)
        branch_id = await self._branch_id(workspace_id, project_id)
        return await self._store.list_mappings(  # type: ignore[no-any-return]
            workspace_id, project_id, branch_id=branch_id, dossier_id=dossier_id
        )

    # ------------------------------------------------------------------ Seed to Review (VIA_WEB)

    async def seed_to_review(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        dossier_id: str,
        *,
        include_events: bool = True,
        include_distances: bool = True,
    ) -> SeedReviewResult:
        """Emit one batched VIA_WEB review proposal, save ResearchNotes, and persist Real↔Fictional mappings."""
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_WRITE)
        if self._mutations is None or self._reader is None or self._journal is None:
            raise ValidationError("Canon suggestions are unavailable.")
        dossier = await self._dossier_for_branch(workspace_id, project_id, dossier_id)

        branch = await self._journal.working_branch(
            workspace_id=workspace_id, project_id=project_id
        )
        branch_id = None if branch.is_root else str(branch.id)
        head = await self._reader.get_head(
            workspace_id=workspace_id, project_id=project_id, branch_id=branch.id
        )

        is_fictional = dossier.parallelism_mode in (
            ParallelismMode.FICTIONAL_PARALLEL,
            ParallelismMode.LOOSE_INSPIRATION,
        )
        real_names = (
            [dossier.anchor_query.split(",")[0].strip()]
            + [p.real_world_name for p in dossier.content.places]
            + [f.real_world_name for f in dossier.content.factions]
        )

        def _safe_text(val: str) -> str:
            return _scrub_real_names(val, real_names) if is_fictional else val

        operations: list[CanonOperation] = []
        place_entity_ids: dict[str, str] = {}
        new_mappings: list[WorldParallelMapping] = []
        updated_content = dossier.content.model_copy(deep=True)
        now = utcnow()

        for place in updated_content.places:
            if not place.selected:
                continue
            display_name = (
                place.real_world_name
                if dossier.parallelism_mode is ParallelismMode.REAL_WORLD
                else place.fictional_name
            ).strip()
            if not display_name:
                continue
            entity_id = place.canon_entity_id or format_canon_id("entity", str(uuid7()))
            place.canon_entity_id = entity_id
            place_entity_ids[place.key] = entity_id
            attrs: dict[str, Any] = {
                "kind": place.kind,
                "description": _safe_text(place.summary or f"{place.kind.title()} in the setting."),
                "reliability_tier": place.reliability_tier.value,
            }
            if place.atmosphere:
                attrs["atmosphere"] = _safe_text(place.atmosphere)
            if place.architecture:
                attrs["architecture"] = _safe_text(place.architecture)
            operations.append(
                CreateEntityOp(
                    id=entity_id,
                    type="Location",
                    name=display_name,
                    attributes=attrs,
                )
            )
            new_mappings.append(
                WorldParallelMapping(
                    workspace_id=workspace_id,
                    project_id=project_id,
                    id=f"wpm_{uuid7()}",
                    branch_id=branch_id,
                    dossier_id=dossier.id,
                    canon_entity_id=entity_id,
                    fictional_name=display_name,
                    real_world_name=place.real_world_name,
                    real_world_kind=place.kind,
                    osm_id=place.osm_id,
                    wikidata_id=place.wikidata_id,
                    lat=place.lat,
                    lon=place.lon,
                    norm_x=place.norm_x,
                    norm_y=place.norm_y,
                    adaptation_notes=place.adaptation_notes,
                    created_at=now,
                    updated_at=now,
                )
            )

        for faction in updated_content.factions:
            if not faction.selected:
                continue
            display_name = (
                faction.real_world_name
                if dossier.parallelism_mode is ParallelismMode.REAL_WORLD
                else faction.fictional_name
            ).strip()
            if not display_name:
                continue
            entity_id = faction.canon_entity_id or format_canon_id("entity", str(uuid7()))
            faction.canon_entity_id = entity_id
            attrs = {
                "kind": faction.kind,
                "description": _safe_text(faction.summary or f"{faction.kind.title()}."),
                "reliability_tier": faction.reliability_tier.value,
            }
            operations.append(
                CreateEntityOp(
                    id=entity_id,
                    type="Faction",
                    name=display_name,
                    attributes=attrs,
                )
            )
            if faction.home_place_key and faction.home_place_key in place_entity_ids:
                operations.append(
                    AssertFactOp(
                        id=format_canon_id("fact", str(uuid7())),
                        proposition=Proposition(
                            subject_id=entity_id,
                            predicate="LOCATED_AT",
                            object=EntityRefObject(
                                entity_id=place_entity_ids[faction.home_place_key],
                                project_id=project_id,
                            ),
                        ),
                        why=f"Seeded from world dossier ({VIA_WEB})",
                    )
                )
            new_mappings.append(
                WorldParallelMapping(
                    workspace_id=workspace_id,
                    project_id=project_id,
                    id=f"wpm_{uuid7()}",
                    branch_id=branch_id,
                    dossier_id=dossier.id,
                    canon_entity_id=entity_id,
                    fictional_name=display_name,
                    real_world_name=faction.real_world_name,
                    real_world_kind=faction.kind,
                    wikidata_id=faction.wikidata_id,
                    adaptation_notes=faction.adaptation_notes,
                    created_at=now,
                    updated_at=now,
                )
            )

        if include_events:
            for ev in updated_content.events:
                if not ev.selected:
                    continue
                ev_name = (
                    ev.real_world_name
                    if dossier.parallelism_mode is ParallelismMode.REAL_WORLD
                    else ev.fictional_name
                ).strip()
                if not ev_name:
                    continue
                loc_ids = [place_entity_ids[k] for k in ev.place_keys if k in place_entity_ids]
                operations.append(
                    CreateEventOp(
                        id=format_canon_id("event", str(uuid7())),
                        kind="historical",
                        name=ev_name,
                        location_ids=loc_ids,
                        world_position=ev.era_label or None,
                    )
                )

        if not operations:
            raise ValidationError(
                "Select at least one place, faction, or event before sending to review."
            )

        proposal = await self._mutations.suggest(
            scope,
            workspace_id=workspace_id,
            project_id=project_id,
            operations=operations,
            expected_head=head,
        )
        reason = (
            f"World research dossier seed ({VIA_WEB}): "
            f"{'real-world' if not is_fictional else 'adapted parallel'} batch ({len(operations)} changes)"
        )
        proposal = await self._mutations.submit(scope, proposal.id, reason)
        # Explicitly run delegation evaluation with VIA_WEB — guaranteed to refuse auto-keep (ADR-027/032).
        proposal = await self._mutations.keep_if_allowed(scope, proposal, via=VIA_WEB)

        # Save cited ResearchNotes (only http/https URLs)
        notes_saved = 0
        if self._research is not None:
            for cit in updated_content.citations[:20]:
                if not (cit.url.startswith("http://") or cit.url.startswith("https://")):
                    continue
                try:
                    await self._research.save_note(
                        scope,
                        workspace_id,
                        project_id,
                        query=dossier.anchor_query,
                        url=cit.url,
                        title=cit.title,
                        excerpt=cit.excerpt or f"[{cit.reliability_tier.value}] {cit.title}",
                        provider=cit.provider,
                        target_kind="dossier",
                        target_id=dossier.id,
                    )
                    notes_saved += 1
                except ValidationError:
                    continue

        for mapping in new_mappings:
            await self._store.save_mapping(mapping)

        suggested_travel: list[dict[str, Any]] = []
        travel_applied = 0
        if include_distances:
            for dist in updated_content.distances:
                if not dist.selected:
                    continue
                from_id = place_entity_ids.get(dist.from_key)
                to_id = place_entity_ids.get(dist.to_key)
                if not from_id or not to_id or from_id == to_id:
                    continue
                suggested_travel.append(
                    {
                        "from_id": from_id,
                        "to_id": to_id,
                        "amount": dist.story_amount,
                        "unit": dist.story_unit,
                        "distance_km": dist.distance_km,
                        "mode": dist.mode,
                        "estimated_minutes": dist.estimated_minutes,
                    }
                )
            # If the entities already exist in canon (e.g., re-sync after approval), apply HowLong directly.
            if self._story_time is not None and suggested_travel:
                try:
                    existing_entities = {
                        e.id
                        for e in await self._reader.list_entities(
                            workspace_id=workspace_id, project_id=project_id, limit=2000
                        )
                    }
                    applicable = [
                        row
                        for row in suggested_travel
                        if row["from_id"] in existing_entities and row["to_id"] in existing_entities
                    ]
                    if applicable:
                        table, ver = await self._story_time.how_long(
                            scope, workspace_id, project_id
                        )
                        merged_travel = list(table.travel)
                        existing_pairs = {(t.from_id, t.to_id) for t in merged_travel}
                        for row in applicable:
                            pair = (row["from_id"], row["to_id"])
                            if (
                                pair not in existing_pairs
                                and (pair[1], pair[0]) not in existing_pairs
                            ):
                                merged_travel.append(
                                    TravelTime(
                                        from_id=row["from_id"],
                                        to_id=row["to_id"],
                                        amount=float(row["amount"]),
                                    )
                                )
                                existing_pairs.add(pair)
                                travel_applied += 1
                        if travel_applied:
                            await self._story_time.set_how_long(
                                scope,
                                workspace_id,
                                project_id,
                                HowLong(travel=merged_travel, lasting=list(table.lasting)),
                                ver,
                            )
                except Exception:
                    logger.debug(
                        "world_research: deferred HowLong sync until canon approval", exc_info=True
                    )

        seeded = replace(
            dossier,
            status=DossierStatus.SEEDED,
            proposal_id=proposal.id,
            content=updated_content,
            updated_at=utcnow(),
        )
        await self._store.save_dossier(seeded)

        return SeedReviewResult(
            dossier_id=dossier.id,
            proposal_id=proposal.id,
            via=VIA_WEB,
            status=proposal.status.value,
            operations_count=len(operations),
            notes_saved=notes_saved,
            mappings_saved=len(new_mappings),
            travel_times_applied=travel_applied,
            suggested_travel_times=tuple(suggested_travel),
        )

    # ------------------------------------------------------------------ Visual Reference Seeding

    async def seed_visuals(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        dossier_id: str,
        *,
        theme_id: ThemeId | None = None,
    ) -> SeedVisualsResult:
        """Seed Wave 2 VisualStyle cues & canon-grounded image draft prompts from researched visuals."""
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_WRITE)
        if self._visuals is None:
            raise CapabilityUnavailableError("Visual styles are not configured.")
        dossier = await self._dossier_for_branch(workspace_id, project_id, dossier_id)

        is_fictional = dossier.parallelism_mode in (
            ParallelismMode.FICTIONAL_PARALLEL,
            ParallelismMode.LOOSE_INSPIRATION,
        )
        real_names = [dossier.anchor_query.split(",")[0].strip()] + [
            p.real_world_name for p in dossier.content.places
        ]
        cues = dossier.content.visual_cues

        def _safe(text: str) -> str:
            return _scrub_real_names(text, real_names) if is_fictional else text

        current = await self._visuals.get_style(scope, workspace_id, project_id)
        chosen_theme = theme_id or current.theme_id
        avoid_parts = [
            p.strip()
            for p in [current.negative_guidance, _safe(cues.avoid_cues)]
            if p and p.strip()
        ]
        merged_negative = ", ".join(dict.fromkeys(avoid_parts))[:1000]
        saved_style = await self._visuals.set_style(
            scope,
            workspace_id,
            project_id,
            theme_id=chosen_theme,
            base_checkpoint=current.base_checkpoint,
            seed_policy=current.seed_policy,
            negative_guidance=merged_negative,
            style_lora_id=current.style_lora_id,
        )

        style_suffix = " ".join(
            part
            for part in [
                _safe(cues.architecture),
                _safe(cues.climate_and_light),
                _safe(cues.palette_and_materials),
            ]
            if part.strip()
        ).strip()
        prompt_seeds: list[str] = [_safe(p).strip() for p in cues.prompt_seeds if p.strip()]
        if not prompt_seeds:
            for p in dossier.content.places[:4]:
                if not p.selected:
                    continue
                name = (
                    p.real_world_name
                    if dossier.parallelism_mode is ParallelismMode.REAL_WORLD
                    else p.fictional_name
                )
                desc = _safe(p.architecture or p.summary or p.kind)
                seed = f"Establishing view of {name}, {desc}".strip(", ")
                if style_suffix:
                    seed = f"{seed}. {style_suffix}"
                prompt_seeds.append(seed[:600])

        return SeedVisualsResult(
            dossier_id=dossier.id,
            style=saved_style,
            prompt_seeds=tuple(prompt_seeds[:8]),
        )

    # ------------------------------------------------------------------ Optional Real-World Anachronism Check

    async def check_anachronisms(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        dossier_id: str,
        *,
        plan_id: str | None = None,
        text: str | None = None,
    ) -> AnachronismCheckReport:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_READ)
        if self._ai is None:
            raise CapabilityUnavailableError("AI checks are not configured.")
        dossier = await self._dossier_for_branch(workspace_id, project_id, dossier_id)

        scene_text = (text or "").strip()
        if not scene_text and plan_id:
            if self._studio_store is None or self._sources is None or self._journal is None:
                raise ValidationError("Studio text lookup is unavailable.")
            branch = await self._journal.working_branch(
                workspace_id=workspace_id, project_id=project_id
            )
            with working_in(None if branch.is_root else branch.id):
                manuscripts = dict(
                    await self._studio_store.manuscripts_for(
                        workspace_id=workspace_id, project_id=project_id, branch_id=branch.id
                    )
                )
            source_id = manuscripts.get(plan_id)
            if not source_id:
                raise NotFoundError("No written text found for that scene.")
            _, version, _ = await self._sources.version(workspace_id, project_id, source_id)
            scene_text = strip_story_marks(version.content or "").strip()
        if not scene_text:
            raise ValidationError("Provide scene text or choose a written scene to check.")

        facts_lines: list[str] = [f"Summary: {dossier.content.summary}"]
        for p in dossier.content.places[:20]:
            facts_lines.append(
                f"Place ({p.reliability_tier.value}): {p.real_world_name} ({p.kind}) — {p.summary}"
            )
        for d in dossier.content.distances[:20]:
            facts_lines.append(
                f"Distance: {d.from_key} <-> {d.to_key}: {d.distance_km} km (~{d.estimated_minutes} min {d.mode})"
            )
        for ev in dossier.content.events[:15]:
            facts_lines.append(f"History ({ev.era_label}): {ev.real_world_name} — {ev.summary}")

        msgs = world_research_anachronism_messages(
            anchor_query=dossier.anchor_query,
            era_genre_brief=dossier.era_genre_brief,
            dossier_facts="\n".join(facts_lines),
            scene_text=scene_text,
        )
        est_tokens = math.ceil(sum(len(m["content"].split()) for m in msgs) * 4 / 3) + 600
        _, api_key, base_url, sink = await resolve_provider(
            settings=self._settings,
            credentials=self._credentials,
            usage=self._usage,
            scope=scope,
            estimated_tokens=est_tokens,
            role=ModelRole.CHECK,
        )
        res = await self._ai.generate_structured(
            messages=msgs,
            response_format=AnachronismCheckReport,
            model=self._model,
            api_key=api_key,
            base_url=base_url,
        )
        await sink(res.usage, res.model)
        return res.parsed  # type: ignore[no-any-return]


__all__ = [
    "SeedReviewResult",
    "SeedVisualsResult",
    "WorldResearchEstimate",
    "WorldResearchService",
]
