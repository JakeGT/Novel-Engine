"""Export, validation, and restore helpers for Archive Format v5 sections (ADR-026, ADR-028)."""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Any

from backend.domain.character_voice import (
    CharacterVoiceProfile,
    CharacterVoiceSample,
    SampleOrigin,
    SampleStatus,
    SceneBeat,
    SceneBeatSheet,
    SpeechRules,
)
from backend.domain.comments import (
    CommentAuthorKind,
    CommentKind,
    CommentReply,
    CommentStatus,
    CommentTargetKind,
    InlineComment,
    InlinePatch,
    PatchStatus,
)
from backend.domain.identity import utcnow
from backend.domain.patches import TextAnchor
from backend.domain.research import ResearchNote
from backend.domain.visuals import (
    DEFAULT_CHECKPOINTS,
    LoraAdapter,
    LoraDataset,
    LoraScopeKind,
    LoraStatus,
    ThemeId,
    VisualStyle,
)
from backend.domain.world_research import (
    DossierStatus,
    ParallelismMode,
    ResearchEffort,
    WorldDossierContent,
    WorldParallelMapping,
    WorldResearchDossier,
)


def _dt(value: str | None) -> datetime:
    return datetime.fromisoformat(value) if value else utcnow()


def _dt_opt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def _style_is_customized(style: VisualStyle) -> bool:
    return (
        style.theme_id is not ThemeId.REALISM
        or style.base_checkpoint != DEFAULT_CHECKPOINTS[ThemeId.REALISM]
        or style.seed_policy != "random"
        or bool(style.negative_guidance)
        or style.style_lora_id is not None
    )


async def collect_excluded_keys(
    *,
    gpu_store: Any,
    workspace_id: str,
    project_id: str,
    version_keys: set[str],
    include_loras: bool,
) -> tuple[set[str], list[str], list[LoraAdapter]]:
    """Return object keys excluded from archive export plus omitted LoRA adapter IDs.

    Keys referenced by canonical ``MediaAssetVersion`` rows, dataset manifests,
    validation grids, and (when ``include_loras=True``) adapter weights are never
    excluded, even if content-addressed hashes overlap with a visual draft.
    """
    if gpu_store is None:
        return set(), [], []
    protected = set(version_keys)
    for dataset in await gpu_store.list_datasets(workspace_id, project_id):
        if dataset.bundle_object_key:
            protected.add(dataset.bundle_object_key)
    adapters: list[LoraAdapter] = list(await gpu_store.list_adapters(workspace_id, project_id))
    omitted_loras: list[str] = []
    for adapter in adapters:
        if adapter.validation_grid_key:
            protected.add(adapter.validation_grid_key)
        if adapter.weights_object_key:
            if include_loras:
                protected.add(adapter.weights_object_key)
            else:
                omitted_loras.append(adapter.id)
    excluded: set[str] = set()
    for draft in await gpu_store.list_drafts(workspace_id, project_id):
        for key in (draft.object_key, draft.preview_key, draft.thumb_key):
            if key and key not in protected:
                excluded.add(key)
    if not include_loras:
        for adapter in adapters:
            if adapter.weights_object_key and adapter.weights_object_key not in protected:
                excluded.add(adapter.weights_object_key)
    return excluded, omitted_loras, adapters


async def export_v5_sections(
    *,
    workspace_id: str,
    project_id: str,
    what_if_ids: list[str],
    comment_store: Any = None,
    research_store: Any = None,
    gpu_store: Any = None,
    character_voice_store: Any = None,
    world_research_store: Any = None,
    adapters: list[LoraAdapter] | None = None,
    omitted_loras: list[str] = (),  # type: ignore[assignment]
    max_entries: int = 50_000,
) -> dict[str, Any]:
    """Serialize non-empty v5/v6 sections before archive checksum calculation."""
    sections: dict[str, Any] = {}

    if comment_store is not None:
        by_id: dict[str, InlineComment] = {}
        for c in await comment_store.list_comments(workspace_id, project_id, branch_id=None):
            by_id[c.id] = c
        for wid in what_if_ids:
            for c in await comment_store.list_comments(workspace_id, project_id, branch_id=wid):
                by_id[c.id] = c
        if by_id:
            exported_comments: list[dict[str, Any]] = []
            for c in sorted(by_id.values(), key=lambda x: (x.created_at, x.id)):
                replies = await comment_store.list_replies(workspace_id, project_id, c.id)
                patches = await comment_store.list_patches(workspace_id, project_id, c.id)
                exported_comments.append(
                    {
                        "id": c.id,
                        "branch": "main" if c.branch_id is None else str(c.branch_id),
                        "target_kind": c.target_kind.value,
                        "target_id": c.target_id,
                        "target_field": c.target_field,
                        "anchor": {
                            "version_id": c.anchor.version_id,
                            "start": c.anchor.start,
                            "end": c.anchor.end,
                            "quote": c.anchor.quote,
                            "prefix": c.anchor.prefix,
                            "suffix": c.anchor.suffix,
                        },
                        "author_kind": c.author_kind.value,
                        "author_user_id": c.author_user_id,
                        "body": c.body,
                        "status": c.status.value,
                        "source_finding_id": c.source_finding_id,
                        "comment_kind": c.comment_kind.value,
                        "origin_target_kind": (
                            c.origin_target_kind.value if c.origin_target_kind else None
                        ),
                        "origin_target_id": c.origin_target_id,
                        "created_at": c.created_at.isoformat(),
                        "updated_at": c.updated_at.isoformat(),
                        "replies": [
                            {
                                "id": r.id,
                                "author_kind": r.author_kind.value,
                                "author_user_id": r.author_user_id,
                                "body": r.body,
                                "agent_run_id": r.agent_run_id,
                                "proposal_id": r.proposal_id,
                                "created_at": r.created_at.isoformat(),
                            }
                            for r in replies
                        ],
                        "patches": [
                            {
                                "id": p.id,
                                "target_kind": p.target_kind.value,
                                "target_id": p.target_id,
                                "target_field": p.target_field,
                                "anchor": {
                                    "version_id": p.anchor.version_id,
                                    "start": p.anchor.start,
                                    "end": p.anchor.end,
                                    "quote": p.anchor.quote,
                                    "prefix": p.anchor.prefix,
                                    "suffix": p.anchor.suffix,
                                },
                                "replacement": p.replacement,
                                "reason": p.reason,
                                "status": p.status.value,
                                "applied_version_id": p.applied_version_id,
                                "agent_run_id": p.agent_run_id,
                                "created_at": p.created_at.isoformat(),
                                "decided_at": p.decided_at.isoformat() if p.decided_at else None,
                            }
                            for p in patches
                        ],
                    }
                )
            sections["inline_comments"] = exported_comments

    if research_store is not None:
        notes = await research_store.list_notes(workspace_id, project_id, limit=max_entries)
        if notes:
            sections["research_notes"] = [
                {
                    "id": n.id,
                    "query": n.query,
                    "url": n.url,
                    "title": n.title,
                    "excerpt": n.excerpt,
                    "provider": n.provider,
                    "target_kind": n.target_kind,
                    "target_id": n.target_id,
                    "created_by": n.created_by,
                    "created_at": n.created_at.isoformat(),
                }
                for n in notes
            ]

    if gpu_store is not None:
        style = await gpu_store.get_visual_style(workspace_id, project_id)
        if _style_is_customized(style):
            sections["visual_style"] = {
                "theme_id": style.theme_id.value,
                "base_checkpoint": style.base_checkpoint,
                "seed_policy": style.seed_policy,
                "negative_guidance": style.negative_guidance,
                "style_lora_id": style.style_lora_id,
                "updated_at": style.updated_at.isoformat(),
            }
        datasets = await gpu_store.list_datasets(workspace_id, project_id)
        if datasets:
            sections["lora_datasets"] = [
                {
                    "id": d.id,
                    "entity_id": d.entity_id,
                    "scope_kind": d.scope_kind.value,
                    "trigger_word": d.trigger_word,
                    "items": list(d.items),
                    "bundle_object_key": d.bundle_object_key,
                    "bundle_sha256": d.bundle_sha256,
                    "locked_at": d.locked_at.isoformat() if d.locked_at else None,
                    "created_by": d.created_by,
                    "created_at": d.created_at.isoformat(),
                }
                for d in datasets
            ]
        all_adapters = (
            adapters
            if adapters is not None
            else await gpu_store.list_adapters(workspace_id, project_id)
        )
        if all_adapters:
            sections["lora_adapters"] = [
                {
                    "id": a.id,
                    "dataset_id": a.dataset_id,
                    "entity_id": a.entity_id,
                    "scope_kind": a.scope_kind.value,
                    "name": a.name,
                    "trigger_word": a.trigger_word,
                    "theme_id": a.theme_id.value,
                    "base_checkpoint": a.base_checkpoint,
                    "status": a.status.value,
                    "branch": "main" if a.branch_id is None else str(a.branch_id),
                    "applies_from": a.applies_from,
                    "applies_until": a.applies_until,
                    "weights_object_key": a.weights_object_key,
                    "weights_sha256": a.weights_sha256,
                    "weights_bytes": a.weights_bytes,
                    "validation_grid_key": a.validation_grid_key,
                    "recipe": dict(a.recipe),
                    "default_strength": a.default_strength,
                    "created_by": a.created_by,
                    "created_at": a.created_at.isoformat(),
                    "activated_at": a.activated_at.isoformat() if a.activated_at else None,
                }
                for a in all_adapters
            ]
        if omitted_loras:
            sections["omitted_lora_weights"] = sorted(set(omitted_loras))

    if character_voice_store is not None:
        profiles = await character_voice_store.list_profiles(workspace_id, project_id)
        if profiles:
            sections["character_voices"] = [
                {
                    "id": p.id,
                    "entity_id": p.entity_id,
                    "branch": "main" if p.branch_id is None else str(p.branch_id),
                    "applies_from": p.applies_from,
                    "applies_until": p.applies_until,
                    "speech_rules": p.speech_rules.as_dict(),
                    "updated_by": p.updated_by,
                    "created_at": p.created_at.isoformat(),
                    "updated_at": p.updated_at.isoformat(),
                }
                for p in sorted(profiles, key=lambda x: (x.entity_id, x.id))
            ]
        kept_samples = await character_voice_store.list_samples(
            workspace_id, project_id, status=SampleStatus.KEPT
        )
        if kept_samples:
            sections["character_voice_samples"] = [
                {
                    "id": s.id,
                    "entity_id": s.entity_id,
                    "branch": "main" if s.branch_id is None else str(s.branch_id),
                    "line": s.line,
                    "register_tag": s.register_tag,
                    "partner_entity_id": s.partner_entity_id,
                    "note": s.note,
                    "origin": s.origin.value,
                    "status": s.status.value,
                    "pinned": s.pinned,
                    "source_text_id": s.source_text_id,
                    "version_id": s.version_id,
                    "created_by": s.created_by,
                    "created_at": s.created_at.isoformat(),
                }
                for s in sorted(kept_samples, key=lambda x: (x.entity_id, x.created_at, x.id))
            ]
        sheets = await character_voice_store.list_beat_sheets(workspace_id, project_id)
        if sheets:
            sections["scene_beat_sheets"] = [
                {
                    "id": sh.id,
                    "plan_id": sh.plan_id,
                    "branch": "main" if sh.branch_id is None else str(sh.branch_id),
                    "opening_bridge": sh.opening_bridge,
                    "beats": [b.as_dict() for b in sh.beats],
                    "show_details": list(sh.show_details),
                    "keep_silent": list(sh.keep_silent),
                    "updated_by": sh.updated_by,
                    "created_at": sh.created_at.isoformat(),
                    "updated_at": sh.updated_at.isoformat(),
                }
                for sh in sorted(sheets, key=lambda x: (x.plan_id, x.branch_id or "", x.id))
            ]

    if world_research_store is not None:
        dossiers = await world_research_store.list_dossiers(
            workspace_id, project_id, all_branches=True, limit=max_entries
        )
        if dossiers:
            sections["world_research_dossiers"] = [
                {
                    "id": d.id,
                    "branch": "main" if d.branch_id is None else str(d.branch_id),
                    "anchor_query": d.anchor_query,
                    "era_genre_brief": d.era_genre_brief,
                    "parallelism_mode": d.parallelism_mode.value,
                    "effort": d.effort.value,
                    "status": d.status.value,
                    "drill_down_entity_id": d.drill_down_entity_id,
                    "job_id": d.job_id,
                    "proposal_id": d.proposal_id,
                    "content": d.content.model_dump(mode="json"),
                    "created_by": d.created_by,
                    "created_at": d.created_at.isoformat(),
                    "updated_at": d.updated_at.isoformat(),
                }
                for d in sorted(dossiers, key=lambda x: (x.created_at, x.id))
            ]
        mappings = await world_research_store.list_mappings(
            workspace_id, project_id, all_branches=True
        )
        if mappings:
            sections["world_parallel_mappings"] = [
                {
                    "id": m.id,
                    "branch": "main" if m.branch_id is None else str(m.branch_id),
                    "dossier_id": m.dossier_id,
                    "canon_entity_id": m.canon_entity_id,
                    "fictional_name": m.fictional_name,
                    "real_world_name": m.real_world_name,
                    "real_world_kind": m.real_world_kind,
                    "osm_id": m.osm_id,
                    "wikidata_id": m.wikidata_id,
                    "lat": m.lat,
                    "lon": m.lon,
                    "norm_x": m.norm_x,
                    "norm_y": m.norm_y,
                    "adaptation_notes": m.adaptation_notes,
                    "created_at": m.created_at.isoformat(),
                    "updated_at": m.updated_at.isoformat(),
                }
                for m in sorted(mappings, key=lambda x: (x.created_at, x.id))
            ]

    return sections


def validate_v5_sections(archive: dict[str, Any], decoded_objects: dict[str, bytes]) -> str | None:
    """Validate optional v5/v6 metadata and LoRA weights checksums; return error string or None."""
    omitted = set(archive.get("omitted_lora_weights") or [])
    for raw in archive.get("lora_adapters") or []:
        if not isinstance(raw, dict):
            return "a lora adapter entry is malformed"
        weights_key = raw.get("weights_object_key")
        adapter_id = raw.get("id")
        if weights_key and adapter_id not in omitted and weights_key in decoded_objects:
            expected_sha = raw.get("weights_sha256")
            if expected_sha:
                actual_sha = hashlib.sha256(decoded_objects[weights_key]).hexdigest()
                if actual_sha != expected_sha:
                    return "lora weights checksum mismatch"
    return None


async def restore_v5_sections(
    *,
    workspace_id: str,
    project_id: str,
    archive: dict[str, Any],
    branches: dict[str, str],
    object_key_map: dict[str, str],
    comment_store: Any = None,
    research_store: Any = None,
    gpu_store: Any = None,
    character_voice_store: Any = None,
    world_research_store: Any = None,
) -> dict[str, int]:
    """Restore v5/v6 sections into the target project idempotently."""
    counts: dict[str, int] = {}

    if comment_store is not None and archive.get("inline_comments"):
        restored_comments = 0
        for raw in archive["inline_comments"]:
            branch_ref = raw.get("branch", "main")
            branch_id = None if branch_ref == "main" else branches.get(branch_ref)
            anc = raw.get("anchor") or {}
            comment = InlineComment(
                workspace_id=workspace_id,
                project_id=project_id,
                id=raw["id"],
                branch_id=branch_id,
                target_kind=CommentTargetKind(raw["target_kind"]),
                target_id=raw["target_id"],
                target_field=raw.get("target_field") or "",
                anchor=TextAnchor(
                    version_id=anc.get("version_id") or "",
                    start=int(anc.get("start", 0)),
                    end=int(anc.get("end", 0)),
                    quote=anc.get("quote") or "",
                    prefix=anc.get("prefix") or "",
                    suffix=anc.get("suffix") or "",
                ),
                author_kind=CommentAuthorKind(raw.get("author_kind", "author")),
                author_user_id=raw.get("author_user_id"),
                body=raw["body"],
                status=CommentStatus(raw.get("status", "open")),
                source_finding_id=raw.get("source_finding_id"),
                comment_kind=CommentKind(raw.get("comment_kind", "note")),
                origin_target_kind=(
                    CommentTargetKind(raw["origin_target_kind"])
                    if raw.get("origin_target_kind")
                    else None
                ),
                origin_target_id=raw.get("origin_target_id"),
                created_at=_dt(raw.get("created_at")),
                updated_at=_dt(raw.get("updated_at")),
            )
            await comment_store.save_comment(comment)
            for rr in raw.get("replies") or []:
                await comment_store.add_reply(
                    CommentReply(
                        workspace_id=workspace_id,
                        project_id=project_id,
                        id=rr["id"],
                        comment_id=comment.id,
                        author_kind=CommentAuthorKind(rr.get("author_kind", "author")),
                        author_user_id=rr.get("author_user_id"),
                        body=rr["body"],
                        agent_run_id=rr.get("agent_run_id"),
                        proposal_id=rr.get("proposal_id"),
                        created_at=_dt(rr.get("created_at")),
                    )
                )
            for pp in raw.get("patches") or []:
                panc = pp.get("anchor") or {}
                await comment_store.save_patch(
                    InlinePatch(
                        workspace_id=workspace_id,
                        project_id=project_id,
                        id=pp["id"],
                        comment_id=comment.id,
                        target_kind=CommentTargetKind(pp["target_kind"]),
                        target_id=pp["target_id"],
                        target_field=pp.get("target_field") or "",
                        anchor=TextAnchor(
                            version_id=panc.get("version_id") or "",
                            start=int(panc.get("start", 0)),
                            end=int(panc.get("end", 0)),
                            quote=panc.get("quote") or "",
                            prefix=panc.get("prefix") or "",
                            suffix=panc.get("suffix") or "",
                        ),
                        replacement=pp["replacement"],
                        reason=pp.get("reason") or "",
                        status=PatchStatus(pp.get("status", "proposed")),
                        applied_version_id=pp.get("applied_version_id"),
                        agent_run_id=pp.get("agent_run_id"),
                        created_at=_dt(pp.get("created_at")),
                        decided_at=_dt_opt(pp.get("decided_at")),
                    )
                )
            restored_comments += 1
        counts["inline_comments"] = restored_comments

    if research_store is not None and archive.get("research_notes"):
        restored_notes = 0
        for raw in archive["research_notes"]:
            await research_store.save_note(
                ResearchNote(
                    workspace_id=workspace_id,
                    project_id=project_id,
                    id=raw["id"],
                    query=raw["query"],
                    url=raw["url"],
                    title=raw.get("title") or "",
                    excerpt=raw["excerpt"],
                    provider=raw.get("provider") or "",
                    target_kind=raw.get("target_kind"),
                    target_id=raw.get("target_id"),
                    created_by=raw.get("created_by"),
                    created_at=_dt(raw.get("created_at")),
                )
            )
            restored_notes += 1
        counts["research_notes"] = restored_notes

    if gpu_store is not None:
        raw_style = archive.get("visual_style")
        if isinstance(raw_style, dict):
            await gpu_store.save_visual_style(
                VisualStyle(
                    workspace_id=workspace_id,
                    project_id=project_id,
                    theme_id=ThemeId(raw_style["theme_id"]),
                    base_checkpoint=raw_style["base_checkpoint"],
                    seed_policy=raw_style.get("seed_policy") or "random",
                    negative_guidance=raw_style.get("negative_guidance") or "",
                    style_lora_id=raw_style.get("style_lora_id"),
                    updated_at=_dt(raw_style.get("updated_at")),
                )
            )
            counts["visual_style"] = 1
        if archive.get("lora_datasets"):
            restored_ds = 0
            for raw in archive["lora_datasets"]:
                bkey = raw.get("bundle_object_key")
                await gpu_store.save_dataset(
                    LoraDataset(
                        workspace_id=workspace_id,
                        project_id=project_id,
                        id=raw["id"],
                        entity_id=raw.get("entity_id"),
                        scope_kind=LoraScopeKind(raw["scope_kind"]),
                        trigger_word=raw["trigger_word"],
                        items=tuple(raw.get("items") or ()),
                        bundle_object_key=object_key_map.get(bkey) if bkey else None,
                        bundle_sha256=raw.get("bundle_sha256"),
                        locked_at=_dt_opt(raw.get("locked_at")),
                        created_by=raw.get("created_by"),
                        created_at=_dt(raw.get("created_at")),
                    )
                )
                restored_ds += 1
            counts["lora_datasets"] = restored_ds
        if archive.get("lora_adapters"):
            omitted = set(archive.get("omitted_lora_weights") or [])
            restored_adapters = 0
            for raw in archive["lora_adapters"]:
                branch_ref = raw.get("branch", "main")
                branch_id = None if branch_ref == "main" else branches.get(branch_ref)
                raw_wkey = raw.get("weights_object_key")
                raw_gkey = raw.get("validation_grid_key")
                status = LoraStatus(raw["status"])
                weights_missing = (
                    raw["id"] in omitted or not raw_wkey or raw_wkey not in object_key_map
                )
                if weights_missing:
                    mapped_wkey = None
                    if status in (LoraStatus.ACTIVE, LoraStatus.AWAITING_REVIEW):
                        status = LoraStatus.NEEDS_RETRAIN
                else:
                    mapped_wkey = object_key_map[raw_wkey]
                await gpu_store.save_adapter(
                    LoraAdapter(
                        workspace_id=workspace_id,
                        project_id=project_id,
                        id=raw["id"],
                        dataset_id=raw.get("dataset_id"),
                        entity_id=raw.get("entity_id"),
                        scope_kind=LoraScopeKind(raw["scope_kind"]),
                        name=raw["name"],
                        trigger_word=raw["trigger_word"],
                        theme_id=ThemeId(raw["theme_id"]),
                        base_checkpoint=raw["base_checkpoint"],
                        status=status,
                        branch_id=branch_id,
                        applies_from=raw.get("applies_from"),
                        applies_until=raw.get("applies_until"),
                        weights_object_key=mapped_wkey,
                        weights_sha256=raw.get("weights_sha256"),
                        weights_bytes=int(raw.get("weights_bytes") or 0),
                        validation_grid_key=object_key_map.get(raw_gkey) if raw_gkey else None,
                        recipe=dict(raw.get("recipe") or {}),
                        default_strength=float(raw.get("default_strength", 0.85)),
                        created_by=raw.get("created_by"),
                        created_at=_dt(raw.get("created_at")),
                        activated_at=_dt_opt(raw.get("activated_at")),
                    )
                )
                restored_adapters += 1
            counts["lora_adapters"] = restored_adapters

    if character_voice_store is not None:
        if archive.get("character_voices"):
            restored_voices = 0
            for raw in archive["character_voices"]:
                branch_ref = raw.get("branch", "main")
                branch_id = None if branch_ref == "main" else branches.get(branch_ref)
                await character_voice_store.upsert_profile(
                    CharacterVoiceProfile(
                        workspace_id=workspace_id,
                        project_id=project_id,
                        id=raw["id"],
                        entity_id=raw["entity_id"],
                        branch_id=branch_id,
                        applies_from=raw.get("applies_from"),
                        applies_until=raw.get("applies_until"),
                        speech_rules=SpeechRules.from_dict(raw.get("speech_rules")),
                        updated_by=raw.get("updated_by"),
                        created_at=_dt(raw.get("created_at")),
                        updated_at=_dt(raw.get("updated_at")),
                    )
                )
                restored_voices += 1
            counts["character_voices"] = restored_voices
        if archive.get("character_voice_samples"):
            restored_samples = 0
            for raw in archive["character_voice_samples"]:
                branch_ref = raw.get("branch", "main")
                branch_id = None if branch_ref == "main" else branches.get(branch_ref)
                await character_voice_store.save_sample(
                    CharacterVoiceSample(
                        workspace_id=workspace_id,
                        project_id=project_id,
                        id=raw["id"],
                        entity_id=raw["entity_id"],
                        branch_id=branch_id,
                        line=raw["line"],
                        register_tag=raw.get("register_tag") or "",
                        partner_entity_id=raw.get("partner_entity_id"),
                        note=raw.get("note") or "",
                        origin=SampleOrigin(raw.get("origin", "author")),
                        status=SampleStatus(raw.get("status", "kept")),
                        pinned=bool(raw.get("pinned", False)),
                        source_text_id=raw.get("source_text_id"),
                        version_id=raw.get("version_id"),
                        created_by=raw.get("created_by"),
                        created_at=_dt(raw.get("created_at")),
                    )
                )
                restored_samples += 1
            counts["character_voice_samples"] = restored_samples
        if archive.get("scene_beat_sheets"):
            restored_sheets = 0
            for raw in archive["scene_beat_sheets"]:
                branch_ref = raw.get("branch", "main")
                branch_id = None if branch_ref == "main" else branches.get(branch_ref)
                raw_beats = raw.get("beats") or []
                beats = tuple(
                    SceneBeat.from_dict(b, fallback_id=f"beat_{idx}")
                    for idx, b in enumerate(raw_beats, start=1)
                    if isinstance(b, dict)
                )
                await character_voice_store.upsert_beat_sheet(
                    SceneBeatSheet(
                        workspace_id=workspace_id,
                        project_id=project_id,
                        id=raw["id"],
                        plan_id=raw["plan_id"],
                        branch_id=branch_id,
                        opening_bridge=raw.get("opening_bridge") or "",
                        beats=beats,
                        show_details=tuple(str(x) for x in (raw.get("show_details") or ())),
                        keep_silent=tuple(str(x) for x in (raw.get("keep_silent") or ())),
                        updated_by=raw.get("updated_by"),
                        created_at=_dt(raw.get("created_at")),
                        updated_at=_dt(raw.get("updated_at")),
                    )
                )
                restored_sheets += 1
            counts["scene_beat_sheets"] = restored_sheets

    if world_research_store is not None:
        if archive.get("world_research_dossiers"):
            restored_dossiers = 0
            for raw in archive["world_research_dossiers"]:
                branch_ref = raw.get("branch", "main")
                branch_id = None if branch_ref == "main" else branches.get(branch_ref)
                await world_research_store.save_dossier(
                    WorldResearchDossier(
                        workspace_id=workspace_id,
                        project_id=project_id,
                        id=raw["id"],
                        branch_id=branch_id,
                        anchor_query=raw["anchor_query"],
                        era_genre_brief=raw.get("era_genre_brief") or "",
                        parallelism_mode=ParallelismMode(
                            raw.get("parallelism_mode", "fictional_parallel")
                        ),
                        effort=ResearchEffort(raw.get("effort", "quick")),
                        status=DossierStatus(raw.get("status", "draft")),
                        drill_down_entity_id=raw.get("drill_down_entity_id"),
                        job_id=raw.get("job_id"),
                        proposal_id=raw.get("proposal_id"),
                        content=WorldDossierContent.model_validate(raw.get("content") or {}),
                        created_by=raw.get("created_by"),
                        created_at=_dt(raw.get("created_at")),
                        updated_at=_dt(raw.get("updated_at")),
                    )
                )
                restored_dossiers += 1
            counts["world_research_dossiers"] = restored_dossiers
        if archive.get("world_parallel_mappings"):
            restored_mappings = 0
            for raw in archive["world_parallel_mappings"]:
                branch_ref = raw.get("branch", "main")
                branch_id = None if branch_ref == "main" else branches.get(branch_ref)
                await world_research_store.save_mapping(
                    WorldParallelMapping(
                        workspace_id=workspace_id,
                        project_id=project_id,
                        id=raw["id"],
                        branch_id=branch_id,
                        dossier_id=raw["dossier_id"],
                        canon_entity_id=raw["canon_entity_id"],
                        fictional_name=raw["fictional_name"],
                        real_world_name=raw["real_world_name"],
                        real_world_kind=raw.get("real_world_kind") or "district",
                        osm_id=raw.get("osm_id"),
                        wikidata_id=raw.get("wikidata_id"),
                        lat=raw.get("lat"),
                        lon=raw.get("lon"),
                        norm_x=raw.get("norm_x"),
                        norm_y=raw.get("norm_y"),
                        adaptation_notes=raw.get("adaptation_notes") or "",
                        created_at=_dt(raw.get("created_at")),
                        updated_at=_dt(raw.get("updated_at")),
                    )
                )
                restored_mappings += 1
            counts["world_parallel_mappings"] = restored_mappings

    return counts


__all__ = [
    "collect_excluded_keys",
    "export_v5_sections",
    "restore_v5_sections",
    "validate_v5_sections",
]
