"""Application workflow for Real-World Research & Parallel Worldbuilding (ADR-032, WLD-001)."""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, replace
from typing import Any

from backend.adapters.system import uuid7
from backend.core.logging import log_event
from backend.domain.ai_routing import ModelRole
from backend.domain.branching import working_in
from backend.domain.canon.assertions import FactVisibility
from backend.domain.canon.propositions import object_value
from backend.domain.errors import CapabilityUnavailableError, NotFoundError, ValidationError
from backend.domain.identity import AccessScope, utcnow
from backend.domain.jobs import Job, JobCancelled, LeaseLost
from backend.domain.prompts import prompt_version
from backend.domain.research import validate_research_query
from backend.domain.tenancy import Permission
from backend.domain.tk_markers import strip_story_marks
from backend.domain.visuals import ThemeId
from backend.domain.world_research import (
    MAX_EXCERPT_CHARS,
    MAX_MANUAL_EXCERPTS,
    SPEED_KMH,
    WORLD_RESEARCH_JOB,
    AnachronismCheckReport,
    DossierCitation,
    DossierStatus,
    ManualExcerpt,
    ParallelismMode,
    ResearchEffort,
    SourceReliabilityTier,
    SynthesizedWorldDossier,
    WorldDossierContent,
    WorldParallelMapping,
    WorldResearchDossier,
    build_drilldown_query,
    is_safe_http_url,
    normalize_coordinates,
    world_research_anachronism_messages,
    world_research_dossier_messages,
)
from backend.domain.world_research_assembly import assemble_dossier_content
from backend.services.ai_confirm import build_send_preview, confirm_ai_spend, estimate_text_tokens
from backend.services.job_runner import JobContext, JobSubmission
from backend.services.provider_route import resolve_provider
from backend.services.world_research_seeding import (
    SeedReviewResult,
    SeedVisualsResult,
    seed_dossier_to_review,
    seed_dossier_visuals,
)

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
            self._runner.register(WORLD_RESEARCH_JOB, self.run, keeps_partial=False)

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

    async def _get_branch_dossier(
        self,
        workspace_id: str,
        project_id: str,
        dossier_id: str,
        *,
        for_write: bool,
    ) -> WorldResearchDossier:
        dossier: WorldResearchDossier | None = await self._store.get_dossier(
            workspace_id, project_id, dossier_id
        )
        if dossier is None:
            raise NotFoundError("World research dossier was not found.")
        branch_id = await self._branch_id(workspace_id, project_id)
        if for_write:
            if dossier.branch_id != branch_id:
                raise NotFoundError(
                    "World research dossier was not found on this line of the story."
                )
        else:
            if dossier.branch_id is not None and dossier.branch_id != branch_id:
                raise NotFoundError(
                    "World research dossier was not found on this line of the story."
                )
        return dossier

    async def _forbidden_story_terms(self, workspace_id: str, project_id: str) -> list[str]:
        """Collect canon names, fictional parallel names, and secret facts/beliefs (fail-closed)."""
        terms: list[str] = []
        if self._reader is not None:
            entities = await self._reader.list_entities(
                workspace_id=workspace_id, project_id=project_id, limit=2000
            )
            for ent in entities:
                if ent.name:
                    terms.append(str(ent.name))
                for alias in ent.aliases:
                    if alias:
                        terms.append(str(alias))
            facts = await self._reader.list_facts(
                workspace_id=workspace_id, project_id=project_id, limit=2000
            )
            for fact in facts:
                if fact.visibility is FactVisibility.SECRET:
                    val = object_value(fact.proposition.object)
                    if isinstance(val, str) and val.strip():
                        terms.append(val.strip())
            beliefs = await self._reader.list_beliefs(
                workspace_id=workspace_id, project_id=project_id, limit=2000
            )
            for belief in beliefs:
                val = object_value(belief.proposition.object)
                if isinstance(val, str) and val.strip():
                    terms.append(val.strip())
        # Include all fictional parallel names (even uncommitted/unapproved ones) so none leak out.
        mappings = await self._store.list_mappings(workspace_id, project_id, all_branches=True)
        for m in mappings:
            if m.fictional_name:
                terms.append(str(m.fictional_name))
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

    async def _prepare_estimate(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        *,
        branch_id: str | None,
        anchor_query: str,
        parallelism_mode: ParallelismMode,
        effort: ResearchEffort,
        drill_down_entity_id: str | None,
        focus: str,
        manual_excerpts: list[dict[str, Any]] | None,
    ) -> tuple[WorldResearchEstimate, WorldParallelMapping | None, list[ManualExcerpt]]:
        safe_anchor, mapping = await self._resolve_anchor_for_request(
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
        cleaned_excerpts = _clean_manual_excerpts(manual_excerpts or [])
        extra_excerpt_tokens = sum(estimate_text_tokens(e.content) for e in cleaned_excerpts)
        prompt_tokens = budget["prompt_tokens"] + extra_excerpt_tokens
        completion_tokens = budget["completion_tokens"]
        sending = await build_send_preview(
            self._previews,
            scope,
            workspace_id,
            project_id,
            role=ModelRole.AGENT.value,
            estimated_tokens=prompt_tokens + completion_tokens,
            words=int(prompt_tokens * 0.75),
        )
        est = WorldResearchEstimate(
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
        return est, mapping, cleaned_excerpts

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
        est, _, _ = await self._prepare_estimate(
            scope,
            workspace_id,
            project_id,
            branch_id=branch_id,
            anchor_query=anchor_query,
            parallelism_mode=parallelism_mode,
            effort=effort,
            drill_down_entity_id=drill_down_entity_id,
            focus=focus,
            manual_excerpts=manual_excerpts,
        )
        return est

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
        if travel_mode.strip().lower() not in SPEED_KMH:
            raise ValidationError("Travel mode must be walking, coach, rail, or car.")

        # Idempotent retry check BEFORE creating a new dossier row so retries never orphan rows.
        clean_key = idempotency_key.strip()
        if clean_key and hasattr(self._runner, "find_by_key"):
            existing_job = await self._runner.find_by_key(
                scope, workspace_id, project_id, clean_key
            )
            if existing_job is not None and existing_job.kind == WORLD_RESEARCH_JOB:
                prev_id = str(existing_job.payload.get("dossier_id") or "")
                prev = (
                    await self._store.get_dossier(workspace_id, project_id, prev_id)
                    if prev_id
                    else None
                )
                if prev is not None:
                    return prev, existing_job

        branch_id = await self._branch_id(workspace_id, project_id)
        est, mapping, cleaned_excerpts = await self._prepare_estimate(
            scope,
            workspace_id,
            project_id,
            branch_id=branch_id,
            anchor_query=anchor_query,
            parallelism_mode=parallelism_mode,
            effort=effort,
            drill_down_entity_id=drill_down_entity_id,
            focus=focus,
            manual_excerpts=manual_excerpts,
        )
        safe_anchor = est.anchor_query
        doing = f"Researching real-world dossier for {safe_anchor}"
        await confirm_ai_spend(
            controls=self._controls,
            workspace_id=workspace_id,
            project_id=project_id,
            estimated_tokens=est.total,
            confirmed_tokens=confirmed_tokens,
            sending=est.sending,
            doing=doing,
        )
        if self._usage is not None:
            await self._usage.ensure_within_limits(
                workspace_id=workspace_id,
                actor_user_id=scope.actor_user_id,
                estimated_tokens=est.total,
            )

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
        try:
            job: Job = await self._runner.submit(
                scope,
                workspace_id,
                project_id,
                JobSubmission(
                    kind=WORLD_RESEARCH_JOB,
                    payload={
                        "dossier_id": dossier_id,
                        "branch_id": branch_id,
                        "anchor_query": safe_anchor,
                        "drill_down_real_name": mapping.real_world_name if mapping else None,
                        "era_genre_brief": dossier.era_genre_brief,
                        "parallelism_mode": parallelism_mode.value,
                        "effort": effort.value,
                        "travel_mode": travel_mode.strip().lower(),
                        "drill_down_entity_id": dossier.drill_down_entity_id,
                        "estimated_tokens": est.total,
                    },
                    idempotency_key=clean_key,
                ),
            )
        except BaseException as error:
            if not isinstance(error, (KeyboardInterrupt, SystemExit)):
                try:
                    await asyncio.shield(
                        self._store.delete_dossier(workspace_id, project_id, dossier_id)
                    )
                except Exception as cleanup_error:  # noqa: BLE001 - preserve original error
                    log_event(
                        logger,
                        "world_research.cleanup_failed",
                        level=logging.WARNING,
                        exc_info=True,
                        error_type=type(cleanup_error).__name__,
                    )
            raise
        if str(job.payload.get("dossier_id") or "") != dossier_id:
            # Concurrent duplicate Idempotency-Key returned an earlier job; remove unused shell.
            await self._store.delete_dossier(workspace_id, project_id, dossier_id)
            other_id = str(job.payload.get("dossier_id") or "")
            other = await self._store.get_dossier(workspace_id, project_id, other_id)
            if other is not None:
                return other, job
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
        geo_lookup_name = str(payload.get("drill_down_real_name") or anchor_query)
        era_genre_brief = str(payload.get("era_genre_brief") or "")
        parallelism_mode = ParallelismMode(payload.get("parallelism_mode", "fictional_parallel"))
        effort = ResearchEffort(payload.get("effort", "quick"))
        travel_mode = str(payload.get("travel_mode") or "walking")
        budget = _EFFORT_BUDGETS[effort]

        dossier = await self._store.get_dossier(workspace_id, project_id, dossier_id)
        if dossier is None:
            raise NotFoundError("World research dossier was not found.")
        await self._require_enabled(ctx.scope, workspace_id, project_id)
        dossier = replace(dossier, status=DossierStatus.RUNNING, updated_at=utcnow())
        await self._store.save_dossier(dossier)

        citations: list[DossierCitation] = []
        seen_urls: set[str] = set()
        notices: list[str] = list(dossier.content.notices)

        def _add_citation(
            url: str, title: str, provider: str, tier: SourceReliabilityTier, excerpt: str = ""
        ) -> None:
            clean_url = url.strip()
            if not clean_url or clean_url in seen_urls or not is_safe_http_url(clean_url):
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
            await ctx.step("Looking up geography and open encyclopedic data", 15)
            geo_matches = (
                await self._open_data.lookup_place(geo_lookup_name, limit=3)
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
            else:
                notices.append(
                    f"No geographic gazetteer match was returned for '{geo_lookup_name}'; "
                    "continuing with encyclopedic and text sources."
                )

            wiki = None
            landmarks: list[Any] = []
            if self._open_data is not None:
                wiki_topic = geo_lookup_name
                if primary_geo is not None:
                    try:
                        wiki_topic = validate_research_query(primary_geo.name)
                    except ValidationError:
                        wiki_topic = geo_lookup_name
                if primary_geo is not None:
                    wiki, landmarks = await asyncio.gather(
                        self._open_data.wikipedia_summary(wiki_topic),
                        self._open_data.overpass_landmarks(
                            primary_geo.lat,
                            primary_geo.lon,
                            limit=budget["landmark_limit"],
                        ),
                    )
                else:
                    wiki = await self._open_data.wikipedia_summary(wiki_topic)

            if wiki is not None:
                _add_citation(
                    wiki.url,
                    f"Wikipedia: {wiki.title}",
                    "wikipedia",
                    SourceReliabilityTier.HISTORICAL,
                    wiki.extract[:600],
                )
            for lm in landmarks:
                _add_citation(
                    lm.url,
                    f"OpenStreetMap: {lm.name}",
                    "openstreetmap",
                    SourceReliabilityTier.GAZETTEER,
                    lm.description,
                )

            web_excerpts: list[str] = []
            if (
                effort in (ResearchEffort.STANDARD, ResearchEffort.DEEP)
                and self._research is not None
            ):
                byok_active = await self._research.is_active_for(workspace_id, project_id)
                if byok_active:
                    await ctx.step("Searching heritage archives and public discussions", 42)
                    base_name = anchor_query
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
                    selected_queries = queries[: budget["web_queries"]]
                    async with ctx.holding():
                        for q_idx, (q_text, tier) in enumerate(selected_queries, start=1):
                            await ctx.step(
                                f"Searching web sources ({q_idx}/{len(selected_queries)})",
                                42 + int((q_idx / max(1, len(selected_queries))) * 22),
                            )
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
                    else {"name": geo_lookup_name}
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
                idempotency_key=f"world_research:{ctx.job.id}",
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
                cost_usd=getattr(res.usage, "cost_usd", 0.0) or 0.0,
            )
            synthesized: SynthesizedWorldDossier = res.parsed

            await ctx.step("Computing map coordinates and travel times", 90)
            story_unit = "hour"
            if self._story_time is not None:
                try:
                    story_unit = await self._story_time.unit(workspace_id, project_id)
                except Exception as error:  # noqa: BLE001 - fall back to default travel unit
                    logger.warning(
                        "world_research.story_unit_fallback",
                        extra={"error_type": type(error).__name__},
                    )
                    story_unit = "hour"

            content = assemble_dossier_content(
                dossier=dossier,
                primary_geo=primary_geo,
                wiki=wiki,
                landmarks=landmarks,
                synthesized=synthesized,
                citations=citations,
                notices=notices,
                travel_mode=travel_mode,
                story_unit=story_unit,
                seen_urls=seen_urls,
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
        except LeaseLost:
            raise
        except BaseException as error:
            if isinstance(error, (KeyboardInterrupt, SystemExit)):
                raise
            final_status = (
                DossierStatus.CANCELLED
                if isinstance(error, (JobCancelled, asyncio.CancelledError))
                else DossierStatus.FAILED
            )
            try:
                await asyncio.shield(
                    self._store.save_dossier(
                        replace(dossier, status=final_status, updated_at=utcnow())
                    )
                )
            except Exception as cleanup_error:  # noqa: BLE001 - preserve original error
                log_event(
                    logger,
                    "world_research.status_save_failed",
                    level=logging.WARNING,
                    exc_info=True,
                    error_type=type(cleanup_error).__name__,
                )
            raise

    # ------------------------------------------------------------------ CRUD & Parallel Map

    async def list_dossiers(
        self, scope: AccessScope, workspace_id: str, project_id: str, *, limit: int = 50
    ) -> list[WorldResearchDossier]:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_READ)
        branch_id = await self._branch_id(workspace_id, project_id)
        return await self._store.list_dossiers(
            workspace_id, project_id, branch_id=branch_id, limit=limit
        )

    async def get_dossier(
        self, scope: AccessScope, workspace_id: str, project_id: str, dossier_id: str
    ) -> WorldResearchDossier:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_READ)
        return await self._get_branch_dossier(workspace_id, project_id, dossier_id, for_write=False)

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
        dossier = await self._get_branch_dossier(
            workspace_id, project_id, dossier_id, for_write=True
        )
        if dossier.status in (DossierStatus.QUEUED, DossierStatus.RUNNING):
            raise ValidationError(
                "Wait until this research dossier finishes running before editing it."
            )
        new_mode = parallelism_mode or dossier.parallelism_mode
        new_content = content if content is not None else dossier.content.model_copy(deep=True)
        if add_manual_excerpts:
            merged = list(new_content.manual_excerpts) + _clean_manual_excerpts(add_manual_excerpts)
            new_content.manual_excerpts = merged[:MAX_MANUAL_EXCERPTS]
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
        await self._get_branch_dossier(workspace_id, project_id, dossier_id, for_write=True)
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
        return await self._store.list_mappings(
            workspace_id, project_id, branch_id=branch_id, dossier_id=dossier_id
        )

    # ------------------------------------------------------------------ Seed to Review & Visuals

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
        """Emit one batched VIA_WEB review proposal, save ResearchNotes, and persist mappings."""
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_WRITE)
        if self._mutations is None or self._reader is None or self._journal is None:
            raise ValidationError("Canon suggestions are unavailable.")
        dossier = await self._get_branch_dossier(
            workspace_id, project_id, dossier_id, for_write=True
        )
        branch = await self._journal.working_branch(
            workspace_id=workspace_id, project_id=project_id
        )
        branch_id = None if branch.is_root else str(branch.id)
        return await seed_dossier_to_review(
            scope=scope,
            workspace_id=workspace_id,
            project_id=project_id,
            dossier=dossier,
            branch_id=branch_id,
            working_branch_id=str(branch.id),
            store=self._store,
            reader=self._reader,
            mutations=self._mutations,
            research=self._research,
            story_time=self._story_time,
            include_events=include_events,
            include_distances=include_distances,
        )

    async def seed_visuals(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        dossier_id: str,
        *,
        theme_id: ThemeId | None = None,
    ) -> SeedVisualsResult:
        """Seed Wave 2 VisualStyle cues & canon-grounded image draft prompts."""
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_WRITE)
        dossier = await self._get_branch_dossier(
            workspace_id, project_id, dossier_id, for_write=True
        )
        return await seed_dossier_visuals(
            scope=scope,
            workspace_id=workspace_id,
            project_id=project_id,
            dossier=dossier,
            visuals=self._visuals,
            theme_id=theme_id,
        )

    # ------------------------------------------------------------------ Grounded Anachronism Check

    async def check_anachronisms(
        self,
        scope: AccessScope,
        workspace_id: str,
        project_id: str,
        dossier_id: str,
        *,
        plan_id: str | None = None,
        text: str | None = None,
        confirmed_tokens: int | None = None,
    ) -> AnachronismCheckReport:
        await self._authorize(scope, workspace_id, project_id, Permission.PROJECT_WRITE)
        if self._ai is None:
            raise CapabilityUnavailableError("AI checks are not configured.")
        dossier = await self._get_branch_dossier(
            workspace_id, project_id, dossier_id, for_write=False
        )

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
            latest = await self._sources.latest_versions_for(workspace_id, project_id, [source_id])
            version = latest.get(source_id)
            scene_text = strip_story_marks(version.content if version is not None else "").strip()
        if not scene_text:
            raise ValidationError("Provide scene text or choose a written scene to check.")

        is_fictional = dossier.parallelism_mode is not ParallelismMode.REAL_WORLD
        facts_lines: list[str] = [f"Summary: {dossier.content.summary}"]
        for p in dossier.content.places[:20]:
            label = (
                f"{p.fictional_name} (adapted from {p.real_world_name})"
                if is_fictional and p.fictional_name != p.real_world_name
                else p.real_world_name
            )
            facts_lines.append(
                f"Place ({p.reliability_tier.value}): {label} ({p.kind}) — {p.summary}"
            )
        for d in dossier.content.distances[:20]:
            facts_lines.append(
                f"Distance: {d.from_key} <-> {d.to_key}: {d.distance_km} km (~{d.estimated_minutes} min {d.mode})"
            )
        for ev in dossier.content.events[:15]:
            ev_label = (
                f"{ev.fictional_name} (parallel of {ev.real_world_name})"
                if is_fictional and ev.fictional_name != ev.real_world_name
                else ev.real_world_name
            )
            facts_lines.append(f"History ({ev.era_label}): {ev_label} — {ev.summary}")

        msgs = world_research_anachronism_messages(
            anchor_query=dossier.anchor_query,
            era_genre_brief=dossier.era_genre_brief,
            dossier_facts="\n".join(facts_lines),
            scene_text=scene_text,
        )
        combined_text = "\n".join(m["content"] for m in msgs)
        est_tokens = estimate_text_tokens(combined_text, overhead=600)
        sending = await build_send_preview(
            self._previews,
            scope,
            workspace_id,
            project_id,
            role=ModelRole.CHECK.value,
            estimated_tokens=est_tokens,
            words=len(combined_text.split()),
        )
        await confirm_ai_spend(
            controls=self._controls,
            workspace_id=workspace_id,
            project_id=project_id,
            estimated_tokens=est_tokens,
            confirmed_tokens=confirmed_tokens,
            sending=sending,
            doing=f"Checking scene for anachronisms against {dossier.anchor_query}",
        )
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
        return res.parsed


__all__ = [
    "SeedReviewResult",
    "SeedVisualsResult",
    "WorldResearchEstimate",
    "WorldResearchService",
]
