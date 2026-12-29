"""PostgreSQL and in-memory stores for GPU endpoints, quotas, styles, LoRAs, and drafts (ADR-028)."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import text

from backend.adapters.credentials import (
    KeyVersionCount,
    RekeyedCredential,
    RekeyReport,
    VerifyReport,
)
from backend.core.crypto import CryptoError, Envelope, envelope_decrypt, envelope_encrypt
from backend.core.database import affected_rows, session_scope
from backend.domain.errors import CapabilityUnavailableError
from backend.domain.identity import utcnow
from backend.domain.visuals import (
    DEFAULT_CHECKPOINTS,
    LoraAdapter,
    LoraDataset,
    LoraScopeKind,
    LoraStatus,
    ThemeId,
    VisualDraft,
    VisualDraftStatus,
    VisualStyle,
    VisualTask,
)


def _pack_env(env: Envelope) -> str:
    return json.dumps(
        {
            "kv": env.key_version,
            "wd": env.wrapped_dek,
            "n": env.nonce,
            "ct": env.ciphertext,
        }
    )


def _unpack_env(raw: str) -> Envelope:
    data = json.loads(raw)
    return Envelope(
        key_version=int(data["kv"]),
        wrapped_dek=str(data["wd"]),
        nonce=str(data["n"]),
        ciphertext=str(data["ct"]),
    )


class _SecretBox:
    def __init__(
        self,
        *,
        kek: str = "",
        key_version: int = 1,
        previous_keks: dict[int, str] | None = None,
    ) -> None:
        self._kek = kek
        self._key_version = key_version
        self._keks = dict(previous_keks or {})
        if kek:
            self._keks[key_version] = kek

    def seal(self, plaintext: str) -> tuple[int, str]:
        if not plaintext:
            return self._key_version, ""
        if not self._kek:
            raise CapabilityUnavailableError("GPU credential encryption requires CREDENTIAL_KEK.")
        env = envelope_encrypt(plaintext, kek=self._kek, key_version=self._key_version)
        return self._key_version, _pack_env(env)

    def missing_version(self, packed: str) -> int | None:
        if not packed:
            return None
        env = _unpack_env(packed)
        return env.key_version if env.key_version not in self._keks else None

    def unseal(self, packed: str) -> str:
        if not packed:
            return ""
        env = _unpack_env(packed)
        kek = self._keks.get(env.key_version)
        if not kek:
            raise CryptoError(f"Missing KEK version {env.key_version}")
        return envelope_decrypt(env, kek=kek)


class InMemoryGpuStore:
    """Hermetic in-memory store mirroring ``PostgresGpuStore`` for unit/contract tests."""

    def __init__(self) -> None:
        self._site: dict[str, Any] | None = None
        self._workspace: dict[str, dict[str, Any]] = {}
        self._usage: dict[tuple[str, date], list[int]] = {}
        self._styles: dict[tuple[str, str], VisualStyle] = {}
        self._datasets: dict[tuple[str, str, str], LoraDataset] = {}
        self._adapters: dict[tuple[str, str, str], LoraAdapter] = {}
        self._drafts: dict[tuple[str, str, str], VisualDraft] = {}

    async def get_site_setup(self) -> dict[str, Any] | None:
        return dict(self._site) if self._site else None

    async def save_site_setup(
        self,
        *,
        base_url: str,
        enabled: bool,
        daily_image_quota: int,
        daily_lora_quota: int,
        bearer_token: str | None = None,
        webhook_secret: str | None = None,
        updated_by: str | None = None,
    ) -> dict[str, Any]:
        prev = self._site or {}
        tok = prev.get("bearer_token", "") if bearer_token is None else bearer_token
        wh = prev.get("webhook_secret", "") if webhook_secret is None else webhook_secret
        self._site = {
            "base_url": base_url.rstrip("/"),
            "enabled": enabled,
            "daily_image_quota": daily_image_quota,
            "daily_lora_quota": daily_lora_quota,
            "bearer_token": tok,
            "webhook_secret": wh,
            "key_last4": tok[-4:] if tok else "",
            "webhook_secret_last4": wh[-4:] if wh else "",
            "updated_by": updated_by,
            "updated_at": utcnow(),
        }
        return dict(self._site)

    async def get_workspace_endpoint(self, workspace_id: str) -> dict[str, Any] | None:
        row = self._workspace.get(workspace_id)
        return dict(row) if row else None

    async def save_workspace_endpoint(
        self,
        workspace_id: str,
        *,
        base_url: str,
        enabled: bool,
        allow_custom_workflows: bool,
        bearer_token: str | None = None,
        webhook_secret: str | None = None,
    ) -> dict[str, Any]:
        prev = self._workspace.get(workspace_id, {})
        tok = prev.get("bearer_token", "") if bearer_token is None else bearer_token
        wh = prev.get("webhook_secret", "") if webhook_secret is None else webhook_secret
        row = {
            "workspace_id": workspace_id,
            "base_url": base_url.rstrip("/"),
            "enabled": enabled,
            "allow_custom_workflows": allow_custom_workflows,
            "bearer_token": tok,
            "webhook_secret": wh,
            "key_last4": tok[-4:] if tok else "",
            "updated_at": utcnow(),
        }
        self._workspace[workspace_id] = row
        return dict(row)

    async def delete_workspace(self, workspace_id: str) -> int:
        removed = 1 if self._workspace.pop(workspace_id, None) is not None else 0
        for key in [k for k in self._usage if k[0] == workspace_id]:
            del self._usage[key]
            removed += 1
        return removed

    async def get_usage(self, workspace_id: str, day: date) -> tuple[int, int]:
        vals = self._usage.get((workspace_id, day), [0, 0])
        return vals[0], vals[1]

    async def record_usage(
        self, workspace_id: str, day: date, *, images: int = 0, loras: int = 0
    ) -> tuple[int, int]:
        vals = self._usage.setdefault((workspace_id, day), [0, 0])
        vals[0] += images
        vals[1] += loras
        return vals[0], vals[1]

    async def reserve_usage(
        self,
        workspace_id: str,
        day: date,
        *,
        images: int = 0,
        loras: int = 0,
        image_cap: int = 0,
        lora_cap: int = 0,
    ) -> tuple[bool, int, int]:
        vals = self._usage.setdefault((workspace_id, day), [0, 0])
        if (images > 0 and vals[0] + images > image_cap) or (
            loras > 0 and vals[1] + loras > lora_cap
        ):
            return False, vals[0], vals[1]
        vals[0] += images
        vals[1] += loras
        return True, vals[0], vals[1]

    async def get_visual_style(self, workspace_id: str, project_id: str) -> VisualStyle:
        existing = self._styles.get((workspace_id, project_id))
        if existing is not None:
            return existing
        return VisualStyle(
            workspace_id=workspace_id,
            project_id=project_id,
            theme_id=ThemeId.REALISM,
            base_checkpoint=DEFAULT_CHECKPOINTS[ThemeId.REALISM],
        )

    async def save_visual_style(self, style: VisualStyle) -> VisualStyle:
        stored = replace(style, updated_at=utcnow())
        self._styles[(style.workspace_id, style.project_id)] = stored
        return stored

    async def save_dataset(self, ds: LoraDataset) -> None:
        self._datasets[(ds.workspace_id, ds.project_id, ds.id)] = ds

    async def get_dataset(
        self, workspace_id: str, project_id: str, dataset_id: str
    ) -> LoraDataset | None:
        return self._datasets.get((workspace_id, project_id, dataset_id))

    async def list_datasets(self, workspace_id: str, project_id: str) -> list[LoraDataset]:
        return [
            d
            for (ws, prj, _), d in self._datasets.items()
            if ws == workspace_id and prj == project_id
        ]

    async def save_adapter(self, adapter: LoraAdapter) -> None:
        self._adapters[(adapter.workspace_id, adapter.project_id, adapter.id)] = adapter

    async def get_adapter(
        self, workspace_id: str, project_id: str, adapter_id: str
    ) -> LoraAdapter | None:
        return self._adapters.get((workspace_id, project_id, adapter_id))

    async def list_adapters(
        self, workspace_id: str, project_id: str, *, entity_id: str | None = None
    ) -> list[LoraAdapter]:
        return [
            a
            for (ws, prj, _), a in self._adapters.items()
            if ws == workspace_id
            and prj == project_id
            and (entity_id is None or a.entity_id == entity_id)
        ]

    async def save_draft(self, draft: VisualDraft) -> None:
        self._drafts[(draft.workspace_id, draft.project_id, draft.id)] = draft

    async def get_draft(
        self, workspace_id: str, project_id: str, draft_id: str
    ) -> VisualDraft | None:
        return self._drafts.get((workspace_id, project_id, draft_id))

    async def list_drafts(
        self,
        workspace_id: str,
        project_id: str,
        *,
        target_kind: str | None = None,
        target_id: str | None = None,
    ) -> list[VisualDraft]:
        items = [
            d
            for (ws, prj, _), d in self._drafts.items()
            if ws == workspace_id
            and prj == project_id
            and (target_kind is None or d.target_kind == target_kind)
            and (target_id is None or d.target_id == target_id)
        ]
        items.sort(key=lambda d: d.created_at, reverse=True)
        return items

    async def delete_discarded_before(self, cutoff: datetime) -> list[VisualDraft]:
        removed: list[VisualDraft] = []
        for key, d in list(self._drafts.items()):
            if d.status is VisualDraftStatus.DISCARDED and d.created_at < cutoff:
                removed.append(d)
                del self._drafts[key]
        return removed

    async def key_versions(self) -> list[KeyVersionCount]:
        return []

    async def rekey(self, *, dry_run: bool = True, audit_actor: str = "") -> RekeyReport:
        return RekeyReport(current_version=1, dry_run=dry_run)

    async def verify(self, *, include_revoked: bool = False) -> VerifyReport:
        return VerifyReport(current_version=1, configured_versions=[1], by_version=[])


class PostgresGpuStore:
    """PostgreSQL store for GPU endpoints, encrypted secrets, quotas, styles, LoRAs, and drafts."""

    def __init__(
        self,
        session_factory: Any,
        *,
        kek: str = "",
        key_version: int = 1,
        previous_keks: dict[int, str] | None = None,
    ) -> None:
        self._sf = session_factory
        self._box = _SecretBox(kek=kek, key_version=key_version, previous_keks=previous_keks)

    async def get_site_setup(self) -> dict[str, Any] | None:
        async with session_scope(self._sf) as s:
            r: Any = (
                await s.execute(
                    text(
                        "SELECT base_url, daily_image_quota, daily_lora_quota, enabled, "
                        "webhook_secret_last4, updated_by, updated_at FROM site_gpu_setup WHERE id = 1"
                    )
                )
            ).fetchone()
            if r is None:
                return None
            sec: Any = (
                await s.execute(
                    text(
                        "SELECT sealed_bearer, sealed_webhook_secret, key_last4 "
                        "FROM site_gpu_secrets WHERE id = 'site'"
                    )
                )
            ).fetchone()
        bearer = self._box.unseal(str(sec[0])) if sec and sec[0] else ""
        wh = self._box.unseal(str(sec[1])) if sec and sec[1] else ""
        return {
            "base_url": str(r[0]),
            "daily_image_quota": int(r[1]),
            "daily_lora_quota": int(r[2]),
            "enabled": bool(r[3]),
            "webhook_secret_last4": str(r[4]),
            "updated_by": r[5],
            "updated_at": r[6],
            "bearer_token": bearer,
            "webhook_secret": wh,
            "key_last4": str(sec[2]) if sec else "",
        }

    async def save_site_setup(
        self,
        *,
        base_url: str,
        enabled: bool,
        daily_image_quota: int,
        daily_lora_quota: int,
        bearer_token: str | None = None,
        webhook_secret: str | None = None,
        updated_by: str | None = None,
    ) -> dict[str, Any]:
        async with session_scope(self._sf) as s:
            prev: Any = (
                await s.execute(
                    text(
                        "SELECT key_version, sealed_bearer, sealed_webhook_secret, key_last4 "
                        "FROM site_gpu_secrets WHERE id = 'site'"
                    )
                )
            ).fetchone()
            prev_kv = int(prev[0]) if prev else self._box._key_version
            kv = prev_kv
            sb = str(prev[1]) if prev else ""
            sw = str(prev[2]) if prev else ""
            last4 = str(prev[3]) if prev else ""
            wh_last4 = ""
            if bearer_token is not None:
                kv, sb = self._box.seal(bearer_token)
                last4 = bearer_token[-4:] if bearer_token else ""
                if webhook_secret is None and sw and prev_kv != kv:
                    _, sw = self._box.seal(self._box.unseal(sw))
            if webhook_secret is not None:
                kv, sw = self._box.seal(webhook_secret)
                wh_last4 = webhook_secret[-4:] if webhook_secret else ""
                if bearer_token is None and sb and prev_kv != kv:
                    _, sb = self._box.seal(self._box.unseal(sb))
            await s.execute(
                text(
                    "INSERT INTO site_gpu_setup "
                    "(id, base_url, daily_image_quota, daily_lora_quota, enabled, "
                    "webhook_secret_last4, updated_by, updated_at) "
                    "VALUES (1, :url, :iq, :lq, :en, :whl, :ub, :now) "
                    "ON CONFLICT (id) DO UPDATE SET base_url = :url, daily_image_quota = :iq, "
                    "daily_lora_quota = :lq, enabled = :en, "
                    "webhook_secret_last4 = CASE WHEN :wh_changed THEN :whl ELSE site_gpu_setup.webhook_secret_last4 END, "
                    "updated_by = :ub, updated_at = :now"
                ),
                {
                    "url": base_url.rstrip("/"),
                    "iq": daily_image_quota,
                    "lq": daily_lora_quota,
                    "en": enabled,
                    "wh_changed": webhook_secret is not None,
                    "whl": wh_last4,
                    "ub": updated_by,
                    "now": utcnow(),
                },
            )
            await s.execute(
                text(
                    "INSERT INTO site_gpu_secrets "
                    "(id, key_version, sealed_bearer, sealed_webhook_secret, key_last4, updated_at) "
                    "VALUES ('site', :kv, :sb, :sw, :l4, :now) "
                    "ON CONFLICT (id) DO UPDATE SET key_version = :kv, sealed_bearer = :sb, "
                    "sealed_webhook_secret = :sw, key_last4 = :l4, updated_at = :now"
                ),
                {"kv": kv, "sb": sb, "sw": sw, "l4": last4, "now": utcnow()},
            )
        return await self.get_site_setup() or {}

    async def get_workspace_endpoint(self, workspace_id: str) -> dict[str, Any] | None:
        async with session_scope(self._sf) as s:
            r: Any = (
                await s.execute(
                    text(
                        "SELECT base_url, enabled, allow_custom_workflows, sealed_bearer, "
                        "sealed_webhook_secret, key_last4, updated_at "
                        "FROM workspace_gpu_endpoints WHERE workspace_id = :ws"
                    ),
                    {"ws": workspace_id},
                )
            ).fetchone()
        if r is None:
            return None
        return {
            "workspace_id": workspace_id,
            "base_url": str(r[0]),
            "enabled": bool(r[1]),
            "allow_custom_workflows": bool(r[2]),
            "bearer_token": self._box.unseal(str(r[3])) if r[3] else "",
            "webhook_secret": self._box.unseal(str(r[4])) if r[4] else "",
            "key_last4": str(r[5]),
            "updated_at": r[6],
        }

    async def save_workspace_endpoint(
        self,
        workspace_id: str,
        *,
        base_url: str,
        enabled: bool,
        allow_custom_workflows: bool,
        bearer_token: str | None = None,
        webhook_secret: str | None = None,
    ) -> dict[str, Any]:
        async with session_scope(self._sf) as s:
            prev: Any = (
                await s.execute(
                    text(
                        "SELECT key_version, sealed_bearer, sealed_webhook_secret, key_last4 "
                        "FROM workspace_gpu_endpoints WHERE workspace_id = :ws"
                    ),
                    {"ws": workspace_id},
                )
            ).fetchone()
            prev_kv = int(prev[0]) if prev else self._box._key_version
            kv = prev_kv
            sb = str(prev[1]) if prev else ""
            sw = str(prev[2]) if prev else ""
            last4 = str(prev[3]) if prev else ""
            if bearer_token is not None:
                kv, sb = self._box.seal(bearer_token)
                last4 = bearer_token[-4:] if bearer_token else ""
                if webhook_secret is None and sw and prev_kv != kv:
                    _, sw = self._box.seal(self._box.unseal(sw))
            if webhook_secret is not None:
                kv, sw = self._box.seal(webhook_secret)
                if bearer_token is None and sb and prev_kv != kv:
                    _, sb = self._box.seal(self._box.unseal(sb))
            await s.execute(
                text(
                    "INSERT INTO workspace_gpu_endpoints "
                    "(workspace_id, base_url, enabled, allow_custom_workflows, key_version, "
                    "sealed_bearer, sealed_webhook_secret, key_last4, updated_at) "
                    "VALUES (:ws, :url, :en, :cw, :kv, :sb, :sw, :l4, :now) "
                    "ON CONFLICT (workspace_id) DO UPDATE SET base_url = :url, enabled = :en, "
                    "allow_custom_workflows = :cw, key_version = :kv, sealed_bearer = :sb, "
                    "sealed_webhook_secret = :sw, key_last4 = :l4, updated_at = :now"
                ),
                {
                    "ws": workspace_id,
                    "url": base_url.rstrip("/"),
                    "en": enabled,
                    "cw": allow_custom_workflows,
                    "kv": kv,
                    "sb": sb,
                    "sw": sw,
                    "l4": last4,
                    "now": utcnow(),
                },
            )
        return await self.get_workspace_endpoint(workspace_id) or {}

    async def delete_workspace(self, workspace_id: str) -> int:
        async with session_scope(self._sf) as s:
            r1 = await s.execute(
                text("DELETE FROM workspace_gpu_endpoints WHERE workspace_id = :ws"),
                {"ws": workspace_id},
            )
            r2 = await s.execute(
                text("DELETE FROM gpu_usage_ledger WHERE workspace_id = :ws"),
                {"ws": workspace_id},
            )
        return affected_rows(r1) + affected_rows(r2)

    async def get_usage(self, workspace_id: str, day: date) -> tuple[int, int]:
        async with session_scope(self._sf) as s:
            r: Any = (
                await s.execute(
                    text(
                        "SELECT images_used, loras_used FROM gpu_usage_ledger "
                        "WHERE workspace_id = :ws AND day = :day"
                    ),
                    {"ws": workspace_id, "day": day},
                )
            ).fetchone()
        return (int(r[0]), int(r[1])) if r else (0, 0)

    async def record_usage(
        self, workspace_id: str, day: date, *, images: int = 0, loras: int = 0
    ) -> tuple[int, int]:
        async with session_scope(self._sf) as s:
            r: Any = (
                await s.execute(
                    text(
                        "INSERT INTO gpu_usage_ledger (workspace_id, day, images_used, loras_used) "
                        "VALUES (:ws, :day, :im, :lo) "
                        "ON CONFLICT (workspace_id, day) DO UPDATE SET "
                        "images_used = gpu_usage_ledger.images_used + :im, "
                        "loras_used = gpu_usage_ledger.loras_used + :lo "
                        "RETURNING images_used, loras_used"
                    ),
                    {"ws": workspace_id, "day": day, "im": images, "lo": loras},
                )
            ).fetchone()
        return int(r[0]), int(r[1])

    async def reserve_usage(
        self,
        workspace_id: str,
        day: date,
        *,
        images: int = 0,
        loras: int = 0,
        image_cap: int = 0,
        lora_cap: int = 0,
    ) -> tuple[bool, int, int]:
        async with session_scope(self._sf) as s:
            await s.execute(
                text(
                    "INSERT INTO gpu_usage_ledger (workspace_id, day, images_used, loras_used) "
                    "VALUES (:ws, :day, 0, 0) ON CONFLICT (workspace_id, day) DO NOTHING"
                ),
                {"ws": workspace_id, "day": day},
            )
            r: Any = (
                await s.execute(
                    text(
                        "SELECT images_used, loras_used FROM gpu_usage_ledger "
                        "WHERE workspace_id = :ws AND day = :day FOR UPDATE"
                    ),
                    {"ws": workspace_id, "day": day},
                )
            ).fetchone()
            cur_im, cur_lo = (int(r[0]), int(r[1])) if r else (0, 0)
            if (images > 0 and cur_im + images > image_cap) or (
                loras > 0 and cur_lo + loras > lora_cap
            ):
                return False, cur_im, cur_lo
            updated: Any = (
                await s.execute(
                    text(
                        "UPDATE gpu_usage_ledger "
                        "SET images_used = images_used + :im, loras_used = loras_used + :lo "
                        "WHERE workspace_id = :ws AND day = :day "
                        "RETURNING images_used, loras_used"
                    ),
                    {"ws": workspace_id, "day": day, "im": images, "lo": loras},
                )
            ).fetchone()
            return True, int(updated[0]), int(updated[1])

    async def get_visual_style(self, workspace_id: str, project_id: str) -> VisualStyle:
        async with session_scope(self._sf) as s:
            r: Any = (
                await s.execute(
                    text(
                        "SELECT theme_id, base_checkpoint, seed_policy, negative_guidance, "
                        "style_lora_id, updated_at FROM visual_styles "
                        "WHERE workspace_id = :ws AND project_id = :prj"
                    ),
                    {"ws": workspace_id, "prj": project_id},
                )
            ).fetchone()
        if r is None:
            return VisualStyle(
                workspace_id=workspace_id,
                project_id=project_id,
                theme_id=ThemeId.REALISM,
                base_checkpoint=DEFAULT_CHECKPOINTS[ThemeId.REALISM],
            )
        return VisualStyle(
            workspace_id=workspace_id,
            project_id=project_id,
            theme_id=ThemeId(str(r[0])),
            base_checkpoint=str(r[1]),
            seed_policy=str(r[2]),
            negative_guidance=str(r[3]),
            style_lora_id=r[4],
            updated_at=r[5],
        )

    async def save_visual_style(self, style: VisualStyle) -> VisualStyle:
        now = utcnow()
        async with session_scope(self._sf) as s:
            await s.execute(
                text(
                    "INSERT INTO visual_styles "
                    "(workspace_id, project_id, theme_id, base_checkpoint, seed_policy, "
                    "negative_guidance, style_lora_id, updated_at) "
                    "VALUES (:ws, :prj, :th, :cp, :sp, :ng, :sl, :now) "
                    "ON CONFLICT (workspace_id, project_id) DO UPDATE SET "
                    "theme_id = :th, base_checkpoint = :cp, seed_policy = :sp, "
                    "negative_guidance = :ng, style_lora_id = :sl, updated_at = :now"
                ),
                {
                    "ws": style.workspace_id,
                    "prj": style.project_id,
                    "th": style.theme_id.value,
                    "cp": style.base_checkpoint,
                    "sp": style.seed_policy,
                    "ng": style.negative_guidance,
                    "sl": style.style_lora_id,
                    "now": now,
                },
            )
        return replace(style, updated_at=now)

    async def save_dataset(self, ds: LoraDataset) -> None:
        async with session_scope(self._sf) as s:
            await s.execute(
                text(
                    "INSERT INTO lora_datasets "
                    "(workspace_id, project_id, id, entity_id, scope_kind, trigger_word, "
                    "items_json, bundle_object_key, bundle_sha256, locked_at, created_by, created_at) "
                    "VALUES (:ws, :prj, :id, :eid, :sk, :tw, CAST(:items AS jsonb), :bk, :bs, :lk, :cb, :ca) "
                    "ON CONFLICT (workspace_id, project_id, id) DO UPDATE SET "
                    "items_json = CAST(:items AS jsonb), bundle_object_key = :bk, "
                    "bundle_sha256 = :bs, locked_at = :lk"
                ),
                {
                    "ws": ds.workspace_id,
                    "prj": ds.project_id,
                    "id": ds.id,
                    "eid": ds.entity_id,
                    "sk": ds.scope_kind.value,
                    "tw": ds.trigger_word,
                    "items": json.dumps(list(ds.items)),
                    "bk": ds.bundle_object_key,
                    "bs": ds.bundle_sha256,
                    "lk": ds.locked_at,
                    "cb": ds.created_by,
                    "ca": ds.created_at,
                },
            )

    def _row_to_dataset(self, r: Any) -> LoraDataset:
        raw_items = r[6] if isinstance(r[6], list) else json.loads(r[6] or "[]")
        return LoraDataset(
            workspace_id=str(r[0]),
            project_id=str(r[1]),
            id=str(r[2]),
            entity_id=r[3],
            scope_kind=LoraScopeKind(str(r[4])),
            trigger_word=str(r[5]),
            items=tuple(raw_items),
            bundle_object_key=r[7],
            bundle_sha256=r[8],
            locked_at=r[9],
            created_by=r[10],
            created_at=r[11],
        )

    async def get_dataset(
        self, workspace_id: str, project_id: str, dataset_id: str
    ) -> LoraDataset | None:
        async with session_scope(self._sf) as s:
            r: Any = (
                await s.execute(
                    text(
                        "SELECT workspace_id, project_id, id, entity_id, scope_kind, trigger_word, "
                        "items_json, bundle_object_key, bundle_sha256, locked_at, created_by, created_at "
                        "FROM lora_datasets WHERE workspace_id = :ws AND project_id = :prj AND id = :id"
                    ),
                    {"ws": workspace_id, "prj": project_id, "id": dataset_id},
                )
            ).fetchone()
        return self._row_to_dataset(r) if r else None

    async def list_datasets(self, workspace_id: str, project_id: str) -> list[LoraDataset]:
        async with session_scope(self._sf) as s:
            rows = (
                await s.execute(
                    text(
                        "SELECT workspace_id, project_id, id, entity_id, scope_kind, trigger_word, "
                        "items_json, bundle_object_key, bundle_sha256, locked_at, created_by, created_at "
                        "FROM lora_datasets WHERE workspace_id = :ws AND project_id = :prj "
                        "ORDER BY created_at DESC"
                    ),
                    {"ws": workspace_id, "prj": project_id},
                )
            ).fetchall()
        return [self._row_to_dataset(r) for r in rows]

    async def save_adapter(self, adapter: LoraAdapter) -> None:
        async with session_scope(self._sf) as s:
            await s.execute(
                text(
                    "INSERT INTO lora_adapters "
                    "(workspace_id, project_id, id, dataset_id, entity_id, scope_kind, name, "
                    "trigger_word, theme_id, base_checkpoint, status, branch_id, applies_from, "
                    "applies_until, weights_object_key, weights_sha256, weights_bytes, "
                    "validation_grid_key, recipe_json, default_strength, created_by, created_at, activated_at) "
                    "VALUES (:ws, :prj, :id, :did, :eid, :sk, :name, :tw, :th, :cp, :st, :br, :af, :au, "
                    ":wk, :ws2, :wb, :vg, CAST(:rec AS jsonb), :str, :cb, :ca, :aa) "
                    "ON CONFLICT (workspace_id, project_id, id) DO UPDATE SET "
                    "status = :st, branch_id = :br, applies_from = :af, applies_until = :au, "
                    "weights_object_key = :wk, weights_sha256 = :ws2, weights_bytes = :wb, "
                    "validation_grid_key = :vg, recipe_json = CAST(:rec AS jsonb), "
                    "default_strength = :str, activated_at = :aa"
                ),
                {
                    "ws": adapter.workspace_id,
                    "prj": adapter.project_id,
                    "id": adapter.id,
                    "did": adapter.dataset_id,
                    "eid": adapter.entity_id,
                    "sk": adapter.scope_kind.value,
                    "name": adapter.name,
                    "tw": adapter.trigger_word,
                    "th": adapter.theme_id.value,
                    "cp": adapter.base_checkpoint,
                    "st": adapter.status.value,
                    "br": adapter.branch_id,
                    "af": adapter.applies_from,
                    "au": adapter.applies_until,
                    "wk": adapter.weights_object_key,
                    "ws2": adapter.weights_sha256,
                    "wb": adapter.weights_bytes,
                    "vg": adapter.validation_grid_key,
                    "rec": json.dumps(adapter.recipe),
                    "str": adapter.default_strength,
                    "cb": adapter.created_by,
                    "ca": adapter.created_at,
                    "aa": adapter.activated_at,
                },
            )

    def _row_to_adapter(self, r: Any) -> LoraAdapter:
        rec = r[18] if isinstance(r[18], dict) else json.loads(r[18] or "{}")
        return LoraAdapter(
            workspace_id=str(r[0]),
            project_id=str(r[1]),
            id=str(r[2]),
            dataset_id=r[3],
            entity_id=r[4],
            scope_kind=LoraScopeKind(str(r[5])),
            name=str(r[6]),
            trigger_word=str(r[7]),
            theme_id=ThemeId(str(r[8])),
            base_checkpoint=str(r[9]),
            status=LoraStatus(str(r[10])),
            branch_id=r[11],
            applies_from=int(r[12]) if r[12] is not None else None,
            applies_until=int(r[13]) if r[13] is not None else None,
            weights_object_key=r[14],
            weights_sha256=r[15],
            weights_bytes=int(r[16] or 0),
            validation_grid_key=r[17],
            recipe=rec,
            default_strength=float(r[19] if r[19] is not None else 0.85),
            created_by=r[20],
            created_at=r[21],
            activated_at=r[22],
        )

    async def get_adapter(
        self, workspace_id: str, project_id: str, adapter_id: str
    ) -> LoraAdapter | None:
        async with session_scope(self._sf) as s:
            r: Any = (
                await s.execute(
                    text(
                        "SELECT workspace_id, project_id, id, dataset_id, entity_id, scope_kind, "
                        "name, trigger_word, theme_id, base_checkpoint, status, branch_id, "
                        "applies_from, applies_until, weights_object_key, weights_sha256, "
                        "weights_bytes, validation_grid_key, recipe_json, default_strength, "
                        "created_by, created_at, activated_at FROM lora_adapters "
                        "WHERE workspace_id = :ws AND project_id = :prj AND id = :id"
                    ),
                    {"ws": workspace_id, "prj": project_id, "id": adapter_id},
                )
            ).fetchone()
        return self._row_to_adapter(r) if r else None

    async def list_adapters(
        self, workspace_id: str, project_id: str, *, entity_id: str | None = None
    ) -> list[LoraAdapter]:
        sql = (
            "SELECT workspace_id, project_id, id, dataset_id, entity_id, scope_kind, "
            "name, trigger_word, theme_id, base_checkpoint, status, branch_id, "
            "applies_from, applies_until, weights_object_key, weights_sha256, "
            "weights_bytes, validation_grid_key, recipe_json, default_strength, "
            "created_by, created_at, activated_at FROM lora_adapters "
            "WHERE workspace_id = :ws AND project_id = :prj"
        )
        params: dict[str, Any] = {"ws": workspace_id, "prj": project_id}
        if entity_id is not None:
            sql += " AND entity_id = :eid"
            params["eid"] = entity_id
        sql += " ORDER BY created_at DESC"
        async with session_scope(self._sf) as s:
            rows = (await s.execute(text(sql), params)).fetchall()
        return [self._row_to_adapter(r) for r in rows]

    async def save_draft(self, draft: VisualDraft) -> None:
        async with session_scope(self._sf) as s:
            await s.execute(
                text(
                    "INSERT INTO visual_drafts "
                    "(workspace_id, project_id, id, branch_id, target_kind, target_id, task, "
                    "theme_id, status, story_time, prompt_text, negative_prompt, manifest_json, "
                    "object_key, preview_key, thumb_key, sha256, width, height, seed, "
                    "kept_asset_id, kept_version_id, job_id, created_by, created_at) "
                    "VALUES (:ws, :prj, :id, :br, :tk, :tid, :task, :th, :st, :tm, :pr, :np, "
                    "CAST(:mf AS jsonb), :ok, :pk, :thk, :sh, :w, :h, :sd, :ka, :kv, :jid, :cb, :ca) "
                    "ON CONFLICT (workspace_id, project_id, id) DO UPDATE SET "
                    "status = :st, object_key = :ok, preview_key = :pk, thumb_key = :thk, "
                    "sha256 = :sh, width = :w, height = :h, seed = :sd, "
                    "kept_asset_id = :ka, kept_version_id = :kv, manifest_json = CAST(:mf AS jsonb)"
                ),
                {
                    "ws": draft.workspace_id,
                    "prj": draft.project_id,
                    "id": draft.id,
                    "br": draft.branch_id,
                    "tk": draft.target_kind,
                    "tid": draft.target_id,
                    "task": draft.task.value,
                    "th": draft.theme_id.value,
                    "st": draft.status.value,
                    "tm": draft.story_time,
                    "pr": draft.prompt_text,
                    "np": draft.negative_prompt,
                    "mf": json.dumps(draft.manifest),
                    "ok": draft.object_key,
                    "pk": draft.preview_key,
                    "thk": draft.thumb_key,
                    "sh": draft.sha256,
                    "w": draft.width,
                    "h": draft.height,
                    "sd": draft.seed,
                    "ka": draft.kept_asset_id,
                    "kv": draft.kept_version_id,
                    "jid": draft.job_id,
                    "cb": draft.created_by,
                    "ca": draft.created_at,
                },
            )

    def _row_to_draft(self, r: Any) -> VisualDraft:
        mf = r[12] if isinstance(r[12], dict) else json.loads(r[12] or "{}")
        return VisualDraft(
            workspace_id=str(r[0]),
            project_id=str(r[1]),
            id=str(r[2]),
            branch_id=r[3],
            target_kind=str(r[4]),
            target_id=str(r[5]),
            task=VisualTask(str(r[6])),
            theme_id=ThemeId(str(r[7])),
            status=VisualDraftStatus(str(r[8])),
            story_time=int(r[9]) if r[9] is not None else None,
            prompt_text=str(r[10]),
            negative_prompt=str(r[11]),
            manifest=mf,
            object_key=r[13],
            preview_key=r[14],
            thumb_key=r[15],
            sha256=r[16],
            width=int(r[17] or 0),
            height=int(r[18] or 0),
            seed=int(r[19]) if r[19] is not None else None,
            kept_asset_id=r[20],
            kept_version_id=r[21],
            job_id=r[22],
            created_by=r[23],
            created_at=r[24],
        )

    async def get_draft(
        self, workspace_id: str, project_id: str, draft_id: str
    ) -> VisualDraft | None:
        async with session_scope(self._sf) as s:
            r: Any = (
                await s.execute(
                    text(
                        "SELECT workspace_id, project_id, id, branch_id, target_kind, target_id, "
                        "task, theme_id, status, story_time, prompt_text, negative_prompt, "
                        "manifest_json, object_key, preview_key, thumb_key, sha256, width, height, "
                        "seed, kept_asset_id, kept_version_id, job_id, created_by, created_at "
                        "FROM visual_drafts WHERE workspace_id = :ws AND project_id = :prj AND id = :id"
                    ),
                    {"ws": workspace_id, "prj": project_id, "id": draft_id},
                )
            ).fetchone()
        return self._row_to_draft(r) if r else None

    async def list_drafts(
        self,
        workspace_id: str,
        project_id: str,
        *,
        target_kind: str | None = None,
        target_id: str | None = None,
    ) -> list[VisualDraft]:
        sql = (
            "SELECT workspace_id, project_id, id, branch_id, target_kind, target_id, "
            "task, theme_id, status, story_time, prompt_text, negative_prompt, "
            "manifest_json, object_key, preview_key, thumb_key, sha256, width, height, "
            "seed, kept_asset_id, kept_version_id, job_id, created_by, created_at "
            "FROM visual_drafts WHERE workspace_id = :ws AND project_id = :prj"
        )
        params: dict[str, Any] = {"ws": workspace_id, "prj": project_id}
        if target_kind is not None:
            sql += " AND target_kind = :tk"
            params["tk"] = target_kind
        if target_id is not None:
            sql += " AND target_id = :tid"
            params["tid"] = target_id
        sql += " ORDER BY created_at DESC"
        async with session_scope(self._sf) as s:
            rows = (await s.execute(text(sql), params)).fetchall()
        return [self._row_to_draft(r) for r in rows]

    async def delete_discarded_before(self, cutoff: datetime) -> list[VisualDraft]:
        async with session_scope(self._sf) as s:
            rows = (
                await s.execute(
                    text(
                        "DELETE FROM visual_drafts WHERE status = 'discarded' AND created_at < :cutoff "
                        "RETURNING workspace_id, project_id, id, branch_id, target_kind, target_id, "
                        "task, theme_id, status, story_time, prompt_text, negative_prompt, "
                        "manifest_json, object_key, preview_key, thumb_key, sha256, width, height, "
                        "seed, kept_asset_id, kept_version_id, job_id, created_by, created_at"
                    ),
                    {"cutoff": cutoff},
                )
            ).fetchall()
        return [self._row_to_draft(r) for r in rows]

    async def key_versions(self) -> list[KeyVersionCount]:
        counts: dict[int, int] = {}
        async with session_scope(self._sf) as s:
            for tbl in ("site_gpu_secrets", "workspace_gpu_endpoints"):
                rows = (
                    await s.execute(
                        text(
                            f"SELECT key_version, COUNT(*) FROM {tbl} "
                            "WHERE sealed_bearer <> '' OR sealed_webhook_secret <> '' "
                            "GROUP BY key_version"
                        )
                    )
                ).fetchall()
                for r in rows:
                    counts[int(r[0])] = counts.get(int(r[0]), 0) + int(r[1])
        return [
            KeyVersionCount(key_version=k, status="active", count=v)
            for k, v in sorted(counts.items())
        ]

    _SECRET_TABLES = (
        ("site_gpu_secrets", "id"),
        ("workspace_gpu_endpoints", "workspace_id"),
    )

    async def _list_secret_rows(self, session: Any) -> list[tuple[str, str, str, int, Any, Any]]:
        collected: list[tuple[str, str, str, int, Any, Any]] = []
        for tbl, pk_col in self._SECRET_TABLES:
            rows = (
                await session.execute(
                    text(
                        f"SELECT {pk_col}, key_version, sealed_bearer, sealed_webhook_secret "
                        f"FROM {tbl} WHERE sealed_bearer <> '' OR sealed_webhook_secret <> ''"
                    )
                )
            ).fetchall()
            for r in rows:
                collected.append((tbl, pk_col, str(r[0]), int(r[1]), r[2], r[3]))
        return collected

    def _unseal_secret_pair(
        self, raw_bearer: Any, raw_webhook: Any
    ) -> tuple[int | None, tuple[str, str] | None]:
        """Return ``(missing_version, (bearer, webhook))`` or ``(None, None)`` if corrupt."""
        try:
            for raw_env in (raw_bearer, raw_webhook):
                if raw_env:
                    mv = self._box.missing_version(str(raw_env))
                    if mv is not None:
                        return mv, None
            bearer = self._box.unseal(str(raw_bearer)) if raw_bearer else ""
            webhook = self._box.unseal(str(raw_webhook)) if raw_webhook else ""
            return None, (bearer, webhook)
        except (CryptoError, json.JSONDecodeError, KeyError, TypeError, ValueError):
            return None, None

    async def rekey(self, *, dry_run: bool = True, audit_actor: str = "") -> RekeyReport:
        report = RekeyReport(current_version=self._box._key_version, dry_run=dry_run)
        async with session_scope(self._sf) as s:
            for tbl, pk_col, row_id, kv, raw_bearer, raw_webhook in await self._list_secret_rows(s):
                report.examined += 1
                if kv == self._box._key_version:
                    report.already_current += 1
                    continue
                missing, opened = self._unseal_secret_pair(raw_bearer, raw_webhook)
                if missing is not None:
                    report.missing_version.setdefault(missing, []).append(f"{tbl}:{row_id}")
                    continue
                if opened is None:
                    report.unopenable.append(f"{tbl}:{row_id}")
                    continue
                sb, sw = opened
                if not dry_run:
                    nkv, nsb = self._box.seal(sb) if sb else (self._box._key_version, "")
                    _, nsw = self._box.seal(sw) if sw else (self._box._key_version, "")
                    await s.execute(
                        text(
                            f"UPDATE {tbl} SET key_version = :kv, sealed_bearer = :sb, "
                            f"sealed_webhook_secret = :sw, updated_at = :now WHERE {pk_col} = :id"
                        ),
                        {"kv": nkv, "sb": nsb, "sw": nsw, "now": utcnow(), "id": row_id},
                    )
                report.rekeyed.append(
                    RekeyedCredential(
                        workspace_id=tbl,
                        credential_id=row_id,
                        from_version=kv,
                    )
                )
        return report

    async def verify(self, *, include_revoked: bool = False) -> VerifyReport:
        check = VerifyReport(
            current_version=self._box._key_version,
            configured_versions=sorted(self._box._keks),
            by_version=[],
        )
        counts: dict[int, int] = {}
        async with session_scope(self._sf) as s:
            for tbl, _pk_col, row_id, kv, raw_bearer, raw_webhook in await self._list_secret_rows(
                s
            ):
                check.checked += 1
                counts[kv] = counts.get(kv, 0) + 1
                missing, opened = self._unseal_secret_pair(raw_bearer, raw_webhook)
                if missing is not None:
                    check.missing_version.setdefault(missing, []).append(f"{tbl}:{row_id}")
                elif opened is None:
                    check.unopenable.append(f"{tbl}:{row_id}")
                else:
                    check.opened += 1
        check.by_version = [
            KeyVersionCount(key_version=k, status="active", count=v)
            for k, v in sorted(counts.items())
        ]
        return check


def today_utc() -> date:
    return datetime.now(UTC).date()


__all__ = ["InMemoryGpuStore", "PostgresGpuStore", "today_utc"]
