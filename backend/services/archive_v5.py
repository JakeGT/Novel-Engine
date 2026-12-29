"""Export, validation, and restore helpers for Archive Format v5/v6 sections (ADR-026, ADR-028, ADR-031, ADR-032)."""

from __future__ import annotations

import hashlib
import math
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any

from pydantic import ValidationError as PydanticValidationError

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


def _is_valid_dt(value: Any, *, required: bool = False) -> bool:
    if value is None:
        return not required
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return False
    return True


def _is_finite_float_opt(value: Any, *, lo: float | None = None, hi: float | None = None) -> bool:
    if value is None:
        return True
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    fv = float(value)
    if not math.isfinite(fv):
        return False
    if lo is not None and fv < lo:
        return False
    if hi is not None and fv > hi:
        return False
    return True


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
    """Return object keys excluded from archive export plus omitted LoRA adapter IDs."""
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
    valid_what_ifs = {str(w) for w in what_if_ids}

    def _keep_branch(branch_id: str | None) -> bool:
        return branch_id is None or str(branch_id) in valid_what_ifs

    if comment_store is not None:
        all_comments = await comment_store.list_comments(
            workspace_id, project_id, all_branches=True
        )
        kept_comments = sorted(
            [c for c in all_comments if _keep_branch(c.branch_id)],
            key=lambda x: (x.created_at, x.id),
        )
        if kept_comments:
            cids = [c.id for c in kept_comments]
            replies_by_cid = await comment_store.list_replies_for(workspace_id, project_id, cids)
            patches_by_cid = await comment_store.list_patches_for(workspace_id, project_id, cids)
            exported_comments: list[dict[str, Any]] = []
            for c in kept_comments:
                replies = replies_by_cid.get(c.id, [])
                patches = patches_by_cid.get(c.id, [])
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
        all_adapters = [
            a
            for a in (
                adapters
                if adapters is not None
                else await gpu_store.list_adapters(workspace_id, project_id)
            )
            if _keep_branch(a.branch_id)
        ]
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
        profiles = [
            p
            for p in await character_voice_store.list_profiles(workspace_id, project_id)
            if _keep_branch(p.branch_id)
        ]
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
        kept_samples = [
            s
            for s in await character_voice_store.list_samples(
                workspace_id, project_id, status=SampleStatus.KEPT
            )
            if _keep_branch(s.branch_id)
        ]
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
        sheets = [
            sh
            for sh in await character_voice_store.list_beat_sheets(workspace_id, project_id)
            if _keep_branch(sh.branch_id)
        ]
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
        dossiers = [
            d
            for d in await world_research_store.list_dossiers(
                workspace_id, project_id, all_branches=True, limit=max_entries
            )
            if _keep_branch(d.branch_id)
        ]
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
        mappings = [
            m
            for m in await world_research_store.list_mappings(
                workspace_id, project_id, all_branches=True
            )
            if _keep_branch(m.branch_id)
        ]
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


def _check_branch_ref(raw: dict[str, Any], known_branches: set[str], label: str) -> str | None:
    ref = raw.get("branch", "main")
    if not isinstance(ref, str) or ref not in known_branches:
        return f"{label} references an unknown branch"
    return None


def _check_section_list(
    archive: dict[str, Any], key: str, max_entries: int
) -> tuple[list[dict[str, Any]] | None, str | None]:
    raw_list = archive.get(key)
    if raw_list is None:
        return None, None
    if not isinstance(raw_list, list):
        return None, f"{key} must be a list"
    if len(raw_list) > max_entries:
        return None, f"{key} exceeds maximum entry count"
    seen_ids: set[str] = set()
    out: list[dict[str, Any]] = []
    for item in raw_list:
        if not isinstance(item, dict):
            return None, f"an entry in {key} is malformed"
        rid = item.get("id")
        if not isinstance(rid, str) or not rid.strip():
            return None, f"an entry in {key} is missing its id"
        if rid in seen_ids:
            return None, f"duplicate id in {key}"
        seen_ids.add(rid)
        out.append(item)
    return out, None


def validate_v5_sections(
    archive: dict[str, Any],
    decoded_objects: dict[str, bytes],
    *,
    max_entries: int = 50_000,
) -> str | None:
    """Validate optional v5/v6 sections, schemas, branch refs, and LoRA weights checksums."""
    known_branches = {"main"}
    for raw_w in archive.get("what_ifs") or []:
        if isinstance(raw_w, dict) and isinstance(raw_w.get("id"), str):
            known_branches.add(raw_w["id"])

    raw_omitted = archive.get("omitted_lora_weights")
    if raw_omitted is not None and (
        not isinstance(raw_omitted, list) or not all(isinstance(x, str) for x in raw_omitted)
    ):
        return "omitted_lora_weights must be a list of strings"
    omitted = set(raw_omitted or [])

    # 1. inline_comments
    comments, err = _check_section_list(archive, "inline_comments", max_entries)
    if err:
        return err
    for raw in comments or []:
        b_err = _check_branch_ref(raw, known_branches, "inline comment")
        if b_err:
            return b_err
        if not isinstance(raw.get("target_id"), str) or not isinstance(raw.get("body"), str):
            return "an inline comment is missing required text fields"
        if not _is_valid_dt(raw.get("created_at")) or not _is_valid_dt(raw.get("updated_at")):
            return "an inline comment has an invalid timestamp"
        try:
            CommentTargetKind(raw["target_kind"])
            CommentAuthorKind(raw.get("author_kind", "author"))
            CommentStatus(raw.get("status", "open"))
            CommentKind(raw.get("comment_kind", "note"))
            if raw.get("origin_target_kind"):
                CommentTargetKind(raw["origin_target_kind"])
        except (KeyError, ValueError):
            return "an inline comment has an invalid enum value"
        anc = raw.get("anchor")
        if anc is not None and not isinstance(anc, dict):
            return "an inline comment anchor is malformed"
        replies = raw.get("replies") or []
        if not isinstance(replies, list) or len(replies) > max_entries:
            return "inline comment replies are malformed"
        for rr in replies:
            if (
                not isinstance(rr, dict)
                or not isinstance(rr.get("id"), str)
                or not isinstance(rr.get("body"), str)
            ):
                return "an inline comment reply is malformed"
            try:
                CommentAuthorKind(rr.get("author_kind", "author"))
            except ValueError:
                return "an inline comment reply has an invalid author_kind"
            if not _is_valid_dt(rr.get("created_at")):
                return "an inline comment reply has an invalid timestamp"
        patches = raw.get("patches") or []
        if not isinstance(patches, list) or len(patches) > max_entries:
            return "inline comment patches are malformed"
        for pp in patches:
            if (
                not isinstance(pp, dict)
                or not isinstance(pp.get("id"), str)
                or not isinstance(pp.get("target_id"), str)
                or not isinstance(pp.get("replacement"), str)
            ):
                return "an inline comment patch is malformed"
            try:
                CommentTargetKind(pp["target_kind"])
                PatchStatus(pp.get("status", "proposed"))
            except (KeyError, ValueError):
                return "an inline comment patch has an invalid enum value"
            if not _is_valid_dt(pp.get("created_at")) or not _is_valid_dt(pp.get("decided_at")):
                return "an inline comment patch has an invalid timestamp"

    # 2. research_notes
    notes, err = _check_section_list(archive, "research_notes", max_entries)
    if err:
        return err
    for raw in notes or []:
        if (
            not isinstance(raw.get("query"), str)
            or not isinstance(raw.get("url"), str)
            or not isinstance(raw.get("excerpt"), str)
        ):
            return "a research note is malformed"
        if not _is_valid_dt(raw.get("created_at")):
            return "a research note has an invalid timestamp"

    # 3. visual_style
    raw_style = archive.get("visual_style")
    if raw_style is not None:
        if not isinstance(raw_style, dict):
            return "visual_style is malformed"
        try:
            ThemeId(raw_style["theme_id"])
        except (KeyError, ValueError):
            return "visual_style has an invalid theme_id"
        if not isinstance(raw_style.get("base_checkpoint"), str):
            return "visual_style is missing base_checkpoint"
        if not _is_valid_dt(raw_style.get("updated_at")):
            return "visual_style has an invalid timestamp"

    # 4. lora_datasets
    datasets, err = _check_section_list(archive, "lora_datasets", max_entries)
    if err:
        return err
    for raw in datasets or []:
        try:
            LoraScopeKind(raw["scope_kind"])
        except (KeyError, ValueError):
            return "a lora dataset has an invalid scope_kind"
        if not isinstance(raw.get("trigger_word"), str):
            return "a lora dataset is missing trigger_word"
        if not _is_valid_dt(raw.get("created_at")) or not _is_valid_dt(raw.get("locked_at")):
            return "a lora dataset has an invalid timestamp"

    # 5. lora_adapters
    adapters, err = _check_section_list(archive, "lora_adapters", max_entries)
    if err:
        return err
    for raw in adapters or []:
        b_err = _check_branch_ref(raw, known_branches, "lora adapter")
        if b_err:
            return b_err
        try:
            LoraScopeKind(raw["scope_kind"])
            ThemeId(raw["theme_id"])
            LoraStatus(raw["status"])
        except (KeyError, ValueError):
            return "a lora adapter has an invalid enum value"
        if (
            not isinstance(raw.get("name"), str)
            or not isinstance(raw.get("trigger_word"), str)
            or not isinstance(raw.get("base_checkpoint"), str)
        ):
            return "a lora adapter is missing required fields"
        if not _is_valid_dt(raw.get("created_at")) or not _is_valid_dt(raw.get("activated_at")):
            return "a lora adapter has an invalid timestamp"
        if not _is_finite_float_opt(raw.get("applies_from")) or not _is_finite_float_opt(
            raw.get("applies_until")
        ):
            return "a lora adapter has an invalid story-time bound"
        weights_key = raw.get("weights_object_key")
        adapter_id = raw.get("id")
        if weights_key and adapter_id not in omitted and weights_key in decoded_objects:
            expected_sha = raw.get("weights_sha256")
            if expected_sha:
                actual_sha = hashlib.sha256(decoded_objects[weights_key]).hexdigest()
                if actual_sha != expected_sha:
                    return "lora weights checksum mismatch"

    # 6. character_voices, character_voice_samples, scene_beat_sheets
    voices, err = _check_section_list(archive, "character_voices", max_entries)
    if err:
        return err
    for raw in voices or []:
        b_err = _check_branch_ref(raw, known_branches, "character voice")
        if b_err:
            return b_err
        if not isinstance(raw.get("entity_id"), str):
            return "a character voice profile is missing entity_id"
        if not _is_finite_float_opt(raw.get("applies_from")) or not _is_finite_float_opt(
            raw.get("applies_until")
        ):
            return "a character voice profile has an invalid story-time bound"
        if not _is_valid_dt(raw.get("created_at")) or not _is_valid_dt(raw.get("updated_at")):
            return "a character voice profile has an invalid timestamp"

    samples, err = _check_section_list(archive, "character_voice_samples", max_entries)
    if err:
        return err
    for raw in samples or []:
        b_err = _check_branch_ref(raw, known_branches, "character voice sample")
        if b_err:
            return b_err
        if not isinstance(raw.get("entity_id"), str) or not isinstance(raw.get("line"), str):
            return "a character voice sample is missing required fields"
        try:
            SampleOrigin(raw.get("origin", "author"))
            SampleStatus(raw.get("status", "kept"))
        except ValueError:
            return "a character voice sample has an invalid enum value"
        if not _is_valid_dt(raw.get("created_at")):
            return "a character voice sample has an invalid timestamp"

    sheets, err = _check_section_list(archive, "scene_beat_sheets", max_entries)
    if err:
        return err
    for raw in sheets or []:
        b_err = _check_branch_ref(raw, known_branches, "scene beat sheet")
        if b_err:
            return b_err
        if not isinstance(raw.get("plan_id"), str):
            return "a scene beat sheet is missing plan_id"
        if raw.get("beats") is not None and not isinstance(raw.get("beats"), list):
            return "a scene beat sheet beats field is malformed"
        if not _is_valid_dt(raw.get("created_at")) or not _is_valid_dt(raw.get("updated_at")):
            return "a scene beat sheet has an invalid timestamp"

    # 7. world_research_dossiers & world_parallel_mappings
    dossiers, err = _check_section_list(archive, "world_research_dossiers", max_entries)
    if err:
        return err
    for raw in dossiers or []:
        b_err = _check_branch_ref(raw, known_branches, "world research dossier")
        if b_err:
            return b_err
        if not isinstance(raw.get("anchor_query"), str) or not raw["anchor_query"].strip():
            return "a world research dossier is missing anchor_query"
        try:
            ParallelismMode(raw.get("parallelism_mode", "fictional_parallel"))
            ResearchEffort(raw.get("effort", "quick"))
            DossierStatus(raw.get("status", "draft"))
        except ValueError:
            return "a world research dossier has an invalid enum value"
        if not _is_valid_dt(raw.get("created_at")) or not _is_valid_dt(raw.get("updated_at")):
            return "a world research dossier has an invalid timestamp"
        try:
            WorldDossierContent.model_validate(raw.get("content") or {})
        except PydanticValidationError:
            return "a world research dossier content payload is malformed"

    mappings, err = _check_section_list(archive, "world_parallel_mappings", max_entries)
    if err:
        return err
    for raw in mappings or []:
        b_err = _check_branch_ref(raw, known_branches, "world parallel mapping")
        if b_err:
            return b_err
        for req_field in ("dossier_id", "canon_entity_id", "fictional_name", "real_world_name"):
            if not isinstance(raw.get(req_field), str) or not raw[req_field].strip():
                return f"a world parallel mapping is missing {req_field}"
        if (
            not _is_finite_float_opt(raw.get("lat"), lo=-90.0, hi=90.0)
            or not _is_finite_float_opt(raw.get("lon"), lo=-180.0, hi=180.0)
            or not _is_finite_float_opt(raw.get("norm_x"), lo=0.0, hi=1.0)
            or not _is_finite_float_opt(raw.get("norm_y"), lo=0.0, hi=1.0)
        ):
            return "a world parallel mapping has out-of-range coordinates"
        if not _is_valid_dt(raw.get("created_at")) or not _is_valid_dt(raw.get("updated_at")):
            return "a world parallel mapping has an invalid timestamp"

    return None


async def restore_v5_sections(
    *,
    workspace_id: str,
    project_id: str,
    archive: dict[str, Any],
    branches: dict[str, str],
    object_key_map: dict[str, str],
    actor_user_id: str | None = None,
    mutation_for: Callable[[str | None], Awaitable[str | None]] | None = None,
    comment_store: Any = None,
    research_store: Any = None,
    gpu_store: Any = None,
    character_voice_store: Any = None,
    world_research_store: Any = None,
) -> dict[str, int]:
    """Restore v5/v6 sections into the target project idempotently without overwriting existing rows."""
    counts: dict[str, int] = {}

    def _resolve_branch(raw: dict[str, Any]) -> tuple[bool, str | None]:
        branch_ref = raw.get("branch", "main")
        if branch_ref == "main":
            return True, None
        mapped = branches.get(str(branch_ref))
        if mapped is None:
            return False, None
        return True, mapped

    def _trusted_user(raw_user: Any) -> str | None:
        if actor_user_id is not None:
            return actor_user_id if raw_user is not None else None
        return str(raw_user) if isinstance(raw_user, str) else None

    if comment_store is not None and archive.get("inline_comments"):
        existing_comment_ids = {
            c.id
            for c in await comment_store.list_comments(workspace_id, project_id, all_branches=True)
        }
        restored_comments = 0
        for raw in archive["inline_comments"]:
            ok, branch_id = _resolve_branch(raw)
            if not ok or raw["id"] in existing_comment_ids:
                continue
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
                author_user_id=_trusted_user(raw.get("author_user_id")),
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
                mapped_prop = (
                    await mutation_for(rr.get("proposal_id"))
                    if (mutation_for is not None and rr.get("proposal_id"))
                    else None
                )
                await comment_store.add_reply(
                    CommentReply(
                        workspace_id=workspace_id,
                        project_id=project_id,
                        id=rr["id"],
                        comment_id=comment.id,
                        author_kind=CommentAuthorKind(rr.get("author_kind", "author")),
                        author_user_id=_trusted_user(rr.get("author_user_id")),
                        body=rr["body"],
                        agent_run_id=None,
                        proposal_id=mapped_prop,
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
                        agent_run_id=None,
                        created_at=_dt(pp.get("created_at")),
                        decided_at=_dt_opt(pp.get("decided_at")),
                    )
                )
            restored_comments += 1
        counts["inline_comments"] = restored_comments

    if research_store is not None and archive.get("research_notes"):
        existing_note_ids = {
            n.id for n in await research_store.list_notes(workspace_id, project_id, limit=50_000)
        }
        restored_notes = 0
        for raw in archive["research_notes"]:
            if raw["id"] in existing_note_ids:
                continue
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
                    created_by=_trusted_user(raw.get("created_by")),
                    created_at=_dt(raw.get("created_at")),
                )
            )
            restored_notes += 1
        counts["research_notes"] = restored_notes

    if gpu_store is not None:
        raw_style = archive.get("visual_style")
        if isinstance(raw_style, dict):
            current_style = await gpu_store.get_visual_style(workspace_id, project_id)
            if not _style_is_customized(current_style):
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
            existing_ds_ids = {
                d.id for d in await gpu_store.list_datasets(workspace_id, project_id)
            }
            restored_ds = 0
            for raw in archive["lora_datasets"]:
                if raw["id"] in existing_ds_ids:
                    continue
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
                        created_by=_trusted_user(raw.get("created_by")),
                        created_at=_dt(raw.get("created_at")),
                    )
                )
                restored_ds += 1
            counts["lora_datasets"] = restored_ds
        if archive.get("lora_adapters"):
            omitted = set(archive.get("omitted_lora_weights") or [])
            existing_adapter_ids = {
                a.id for a in await gpu_store.list_adapters(workspace_id, project_id)
            }
            restored_adapters = 0
            for raw in archive["lora_adapters"]:
                ok, branch_id = _resolve_branch(raw)
                if not ok or raw["id"] in existing_adapter_ids:
                    continue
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
                        created_by=_trusted_user(raw.get("created_by")),
                        created_at=_dt(raw.get("created_at")),
                        activated_at=_dt_opt(raw.get("activated_at")),
                    )
                )
                restored_adapters += 1
            counts["lora_adapters"] = restored_adapters

    if character_voice_store is not None:
        if archive.get("character_voices"):
            existing_voice_ids = {
                p.id for p in await character_voice_store.list_profiles(workspace_id, project_id)
            }
            restored_voices = 0
            for raw in archive["character_voices"]:
                ok, branch_id = _resolve_branch(raw)
                if not ok or raw["id"] in existing_voice_ids:
                    continue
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
                        updated_by=_trusted_user(raw.get("updated_by")),
                        created_at=_dt(raw.get("created_at")),
                        updated_at=_dt(raw.get("updated_at")),
                    )
                )
                restored_voices += 1
            counts["character_voices"] = restored_voices
        if archive.get("character_voice_samples"):
            existing_sample_ids = {
                s.id for s in await character_voice_store.list_samples(workspace_id, project_id)
            }
            restored_samples = 0
            for raw in archive["character_voice_samples"]:
                ok, branch_id = _resolve_branch(raw)
                if not ok or raw["id"] in existing_sample_ids:
                    continue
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
                        created_by=_trusted_user(raw.get("created_by")),
                        created_at=_dt(raw.get("created_at")),
                    )
                )
                restored_samples += 1
            counts["character_voice_samples"] = restored_samples
        if archive.get("scene_beat_sheets"):
            existing_sheet_keys = {
                (sh.plan_id, sh.branch_id)
                for sh in await character_voice_store.list_beat_sheets(workspace_id, project_id)
            }
            restored_sheets = 0
            for raw in archive["scene_beat_sheets"]:
                ok, branch_id = _resolve_branch(raw)
                if not ok or (raw["plan_id"], branch_id) in existing_sheet_keys:
                    continue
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
                        updated_by=_trusted_user(raw.get("updated_by")),
                        created_at=_dt(raw.get("created_at")),
                        updated_at=_dt(raw.get("updated_at")),
                    )
                )
                restored_sheets += 1
            counts["scene_beat_sheets"] = restored_sheets

    if world_research_store is not None:
        if archive.get("world_research_dossiers"):
            existing_dossier_ids = {
                d.id
                for d in await world_research_store.list_dossiers(
                    workspace_id, project_id, all_branches=True, limit=50_000
                )
            }
            restored_dossiers = 0
            for raw in archive["world_research_dossiers"]:
                ok, branch_id = _resolve_branch(raw)
                if not ok or raw["id"] in existing_dossier_ids:
                    continue
                raw_status = DossierStatus(raw.get("status", "draft"))
                # Jobs are never archived; downgrade in-flight statuses so UI never polls dead jobs.
                restored_status = (
                    DossierStatus.CANCELLED
                    if raw_status in (DossierStatus.QUEUED, DossierStatus.RUNNING)
                    else raw_status
                )
                mapped_prop = (
                    await mutation_for(raw.get("proposal_id"))
                    if (mutation_for is not None and raw.get("proposal_id"))
                    else None
                )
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
                        status=restored_status,
                        drill_down_entity_id=raw.get("drill_down_entity_id"),
                        job_id=None,
                        proposal_id=mapped_prop,
                        content=WorldDossierContent.model_validate(raw.get("content") or {}),
                        created_by=_trusted_user(raw.get("created_by")),
                        created_at=_dt(raw.get("created_at")),
                        updated_at=_dt(raw.get("updated_at")),
                    )
                )
                restored_dossiers += 1
            counts["world_research_dossiers"] = restored_dossiers
        if archive.get("world_parallel_mappings"):
            existing_mapping_ids = {
                m.id
                for m in await world_research_store.list_mappings(
                    workspace_id, project_id, all_branches=True
                )
            }
            to_save: list[WorldParallelMapping] = []
            for raw in archive["world_parallel_mappings"]:
                ok, branch_id = _resolve_branch(raw)
                if not ok or raw["id"] in existing_mapping_ids:
                    continue
                to_save.append(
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
            if to_save:
                if hasattr(world_research_store, "save_mappings"):
                    await world_research_store.save_mappings(to_save)
                else:
                    for mapping in to_save:
                        await world_research_store.save_mapping(mapping)
            counts["world_parallel_mappings"] = len(to_save)

    return counts


__all__ = [
    "collect_excluded_keys",
    "export_v5_sections",
    "restore_v5_sections",
    "validate_v5_sections",
]
