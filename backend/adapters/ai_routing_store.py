"""PostgreSQL and in-memory stores for custom AI endpoints, per-role routing, and hosted AUP acceptances (ADR-029)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import text

from backend.core.crypto import (
    CryptoError,
    Envelope,
    envelope_decrypt,
    envelope_encrypt,
    rewrap_envelope,
)
from backend.core.database import session_scope
from backend.domain.ai_routing import (
    CustomEndpoint,
    ModelRole,
    ReasoningEffort,
    RoleRouteSetting,
)
from backend.domain.errors import CapabilityUnavailableError, ValidationError
from backend.domain.identity import utcnow


def _check_key_destination(old_url: str, new_url: str, has_key: bool) -> None:
    if has_key and old_url != new_url:
        raise ValidationError("Replace or clear the saved API key when changing the endpoint URL.")


def _hint(secret: str) -> str:
    trimmed = secret.strip()
    if len(trimmed) <= 4:
        return "••••"
    return f"••••{trimmed[-4:]}"


class PostgresAiRoutingStore:
    """Stores custom endpoints (with envelope-encrypted keys), role routes, and AUP acceptances."""

    def __init__(
        self,
        session_factory: Any,
        *,
        kek: str = "",
        kek_version: int = 1,
        previous_keks: dict[int, str] | None = None,
    ) -> None:
        self._factory = session_factory
        self._kek = kek
        self._kek_version = kek_version
        self._previous_keks = dict(previous_keks or {})

    def _keys(self) -> dict[int, str]:
        keys = dict(self._previous_keks)
        if self._kek:
            keys[self._kek_version] = self._kek
        return keys

    def _seal(self, secret: str) -> tuple[int, str, str, str]:
        if not self._kek:
            raise CapabilityUnavailableError(
                "No credential encryption key (CREDENTIAL_KEK) is configured on this server."
            )
        env = envelope_encrypt(secret, kek=self._kek, key_version=self._kek_version)
        return env.key_version, env.wrapped_dek, f"{env.nonce}:{env.ciphertext}", _hint(secret)

    def _unseal(self, *, key_version: int, sealed_dek: str, sealed_secret: str) -> str:
        if not sealed_dek or not sealed_secret:
            return ""
        kek = self._keys().get(key_version)
        if not kek:
            raise CapabilityUnavailableError(
                "The stored custom endpoint key cannot be opened with the server's current keys."
            )
        nonce, ciphertext = sealed_secret.split(":", 1)
        return envelope_decrypt(
            Envelope(
                key_version=key_version,
                wrapped_dek=sealed_dek,
                nonce=nonce,
                ciphertext=ciphertext,
            ),
            kek=kek,
        )

    # --- Custom endpoints ---------------------------------------------------------

    async def list_endpoints(self, workspace_id: str) -> list[CustomEndpoint]:
        async with session_scope(self._factory) as db:
            rows = (
                await db.execute(
                    text(
                        """
                        SELECT id, workspace_id, label, base_url, structured_mode,
                               supports_images, supports_streaming, key_version,
                               sealed_dek, key_hint, created_at, updated_at
                        FROM workspace_ai_endpoints
                        WHERE workspace_id = :ws
                        ORDER BY created_at ASC, id ASC
                        """
                    ),
                    {"ws": workspace_id},
                )
            ).fetchall()
        return [self._row_to_endpoint(r) for r in rows]

    async def get_endpoint(self, workspace_id: str, endpoint_id: str) -> CustomEndpoint | None:
        async with session_scope(self._factory) as db:
            row = (
                await db.execute(
                    text(
                        """
                        SELECT id, workspace_id, label, base_url, structured_mode,
                               supports_images, supports_streaming, key_version,
                               sealed_dek, key_hint, created_at, updated_at
                        FROM workspace_ai_endpoints
                        WHERE workspace_id = :ws AND id = :id
                        """
                    ),
                    {"ws": workspace_id, "id": endpoint_id},
                )
            ).first()
        return self._row_to_endpoint(row) if row is not None else None

    async def create_endpoint(
        self,
        *,
        workspace_id: str,
        endpoint_id: str,
        label: str,
        base_url: str,
        structured_mode: str,
        supports_images: bool,
        supports_streaming: bool,
        api_key: str | None,
        actor_user_id: str | None,
    ) -> CustomEndpoint:
        key_version, sealed_dek, sealed_secret, key_hint = (
            self._seal(api_key) if api_key else (self._kek_version, "", "", "")
        )
        now = utcnow()
        async with session_scope(self._factory) as db:
            await db.execute(
                text(
                    """
                    INSERT INTO workspace_ai_endpoints (
                        workspace_id, id, label, base_url, structured_mode,
                        supports_images, supports_streaming, key_version,
                        sealed_dek, sealed_secret, key_hint, created_by, created_at, updated_at
                    ) VALUES (
                        :ws, :id, :label, :base_url, :structured_mode,
                        :supports_images, :supports_streaming, :key_version,
                        :sealed_dek, :sealed_secret, :key_hint, :actor, :now, :now
                    )
                    """
                ),
                {
                    "ws": workspace_id,
                    "id": endpoint_id,
                    "label": label,
                    "base_url": base_url,
                    "structured_mode": structured_mode,
                    "supports_images": supports_images,
                    "supports_streaming": supports_streaming,
                    "key_version": key_version,
                    "sealed_dek": sealed_dek,
                    "sealed_secret": sealed_secret,
                    "key_hint": key_hint,
                    "actor": actor_user_id,
                    "now": now,
                },
            )
        return CustomEndpoint(
            id=endpoint_id,
            workspace_id=workspace_id,
            label=label,
            base_url=base_url,
            structured_mode=structured_mode,
            supports_images=supports_images,
            supports_streaming=supports_streaming,
            has_api_key=bool(sealed_dek),
            key_hint=key_hint,
            key_version=key_version,
            created_at=now,
            updated_at=now,
        )

    async def update_endpoint(
        self,
        *,
        workspace_id: str,
        endpoint_id: str,
        label: str,
        base_url: str,
        structured_mode: str,
        supports_images: bool,
        supports_streaming: bool,
        api_key: str | None = None,
        clear_api_key: bool = False,
    ) -> CustomEndpoint | None:
        now = utcnow()
        async with session_scope(self._factory) as db:
            # Check the key we will actually retain, even during concurrent edits.
            if not clear_api_key and not api_key:
                current = (
                    await db.execute(
                        text(
                            "SELECT base_url, sealed_dek FROM workspace_ai_endpoints "
                            "WHERE workspace_id = :ws AND id = :id FOR UPDATE"
                        ),
                        {"ws": workspace_id, "id": endpoint_id},
                    )
                ).fetchone()
                if current is None:
                    return None
                _check_key_destination(current.base_url, base_url, bool(current.sealed_dek))
            if clear_api_key:
                await db.execute(
                    text(
                        """
                        UPDATE workspace_ai_endpoints
                        SET label = :label, base_url = :base_url,
                            structured_mode = :structured_mode,
                            supports_images = :supports_images,
                            supports_streaming = :supports_streaming,
                            key_version = :kv, sealed_dek = '', sealed_secret = '',
                            key_hint = '', updated_at = :now
                        WHERE workspace_id = :ws AND id = :id
                        """
                    ),
                    {
                        "ws": workspace_id,
                        "id": endpoint_id,
                        "label": label,
                        "base_url": base_url,
                        "structured_mode": structured_mode,
                        "supports_images": supports_images,
                        "supports_streaming": supports_streaming,
                        "kv": self._kek_version,
                        "now": now,
                    },
                )
            elif api_key:
                key_version, sealed_dek, sealed_secret, key_hint = self._seal(api_key)
                await db.execute(
                    text(
                        """
                        UPDATE workspace_ai_endpoints
                        SET label = :label, base_url = :base_url,
                            structured_mode = :structured_mode,
                            supports_images = :supports_images,
                            supports_streaming = :supports_streaming,
                            key_version = :kv, sealed_dek = :dek,
                            sealed_secret = :sec, key_hint = :hint, updated_at = :now
                        WHERE workspace_id = :ws AND id = :id
                        """
                    ),
                    {
                        "ws": workspace_id,
                        "id": endpoint_id,
                        "label": label,
                        "base_url": base_url,
                        "structured_mode": structured_mode,
                        "supports_images": supports_images,
                        "supports_streaming": supports_streaming,
                        "kv": key_version,
                        "dek": sealed_dek,
                        "sec": sealed_secret,
                        "hint": key_hint,
                        "now": now,
                    },
                )
            else:
                await db.execute(
                    text(
                        """
                        UPDATE workspace_ai_endpoints
                        SET label = :label, base_url = :base_url,
                            structured_mode = :structured_mode,
                            supports_images = :supports_images,
                            supports_streaming = :supports_streaming,
                            updated_at = :now
                        WHERE workspace_id = :ws AND id = :id
                        """
                    ),
                    {
                        "ws": workspace_id,
                        "id": endpoint_id,
                        "label": label,
                        "base_url": base_url,
                        "structured_mode": structured_mode,
                        "supports_images": supports_images,
                        "supports_streaming": supports_streaming,
                        "now": now,
                    },
                )
        return await self.get_endpoint(workspace_id, endpoint_id)

    async def delete_endpoint(self, workspace_id: str, endpoint_id: str) -> bool:
        provider_key = f"custom:{endpoint_id}"
        async with session_scope(self._factory) as db:
            res = await db.execute(
                text("DELETE FROM workspace_ai_endpoints WHERE workspace_id = :ws AND id = :id"),
                {"ws": workspace_id, "id": endpoint_id},
            )
            await db.execute(
                text(
                    "DELETE FROM workspace_ai_role_routes "
                    "WHERE workspace_id = :ws AND provider = :prov"
                ),
                {"ws": workspace_id, "prov": provider_key},
            )
            await db.execute(
                text(
                    "DELETE FROM project_ai_role_routes "
                    "WHERE workspace_id = :ws AND provider = :prov"
                ),
                {"ws": workspace_id, "prov": provider_key},
            )
            return bool(res.rowcount)  # type: ignore[attr-defined]

    async def resolve_endpoint_secret(
        self, workspace_id: str, endpoint_id: str
    ) -> tuple[CustomEndpoint, str] | None:
        async with session_scope(self._factory) as db:
            row = (
                await db.execute(
                    text(
                        """
                        SELECT id, workspace_id, label, base_url, structured_mode,
                               supports_images, supports_streaming, key_version,
                               sealed_dek, sealed_secret, key_hint, created_at, updated_at
                        FROM workspace_ai_endpoints
                        WHERE workspace_id = :ws AND id = :id
                        """
                    ),
                    {"ws": workspace_id, "id": endpoint_id},
                )
            ).first()
        if row is None:
            return None
        endpoint = CustomEndpoint(
            id=str(row[0]),
            workspace_id=str(row[1]),
            label=str(row[2]),
            base_url=str(row[3]),
            structured_mode=str(row[4]),
            supports_images=bool(row[5]),
            supports_streaming=bool(row[6]),
            has_api_key=bool(row[8]),
            key_hint=str(row[10] or ""),
            key_version=int(row[7]),
            created_at=row[11],
            updated_at=row[12],
        )
        secret = (
            self._unseal(
                key_version=int(row[7]),
                sealed_dek=str(row[8] or ""),
                sealed_secret=str(row[9] or ""),
            )
            if row[8]
            else ""
        )
        return endpoint, secret

    @staticmethod
    def _row_to_endpoint(row: Any) -> CustomEndpoint:
        return CustomEndpoint(
            id=str(row[0]),
            workspace_id=str(row[1]),
            label=str(row[2]),
            base_url=str(row[3]),
            structured_mode=str(row[4]),
            supports_images=bool(row[5]),
            supports_streaming=bool(row[6]),
            has_api_key=bool(row[8]),
            key_hint=str(row[9] or ""),
            key_version=int(row[7]),
            created_at=row[10],
            updated_at=row[11],
        )

    # --- Role routes (workspace + project) ----------------------------------------

    async def list_workspace_role_routes(self, workspace_id: str) -> list[RoleRouteSetting]:
        async with session_scope(self._factory) as db:
            rows = (
                await db.execute(
                    text(
                        """
                        SELECT role, provider, model, reasoning_effort
                        FROM workspace_ai_role_routes
                        WHERE workspace_id = :ws
                        ORDER BY role ASC
                        """
                    ),
                    {"ws": workspace_id},
                )
            ).fetchall()
        return [
            RoleRouteSetting(
                role=ModelRole(str(r[0])),
                provider=str(r[1]),
                model=str(r[2]),
                reasoning_effort=ReasoningEffort(str(r[3] or "default")),
                source="workspace",
            )
            for r in rows
        ]

    async def set_workspace_role_route(
        self,
        *,
        workspace_id: str,
        role: ModelRole,
        provider: str,
        model: str,
        reasoning_effort: ReasoningEffort,
        actor_user_id: str | None,
    ) -> RoleRouteSetting:
        async with session_scope(self._factory) as db:
            await db.execute(
                text(
                    """
                    INSERT INTO workspace_ai_role_routes (
                        workspace_id, role, provider, model, reasoning_effort, updated_by, updated_at
                    ) VALUES (:ws, :role, :provider, :model, :effort, :actor, now())
                    ON CONFLICT (workspace_id, role) DO UPDATE SET
                        provider = EXCLUDED.provider,
                        model = EXCLUDED.model,
                        reasoning_effort = EXCLUDED.reasoning_effort,
                        updated_by = EXCLUDED.updated_by,
                        updated_at = now()
                    """
                ),
                {
                    "ws": workspace_id,
                    "role": role.value,
                    "provider": provider,
                    "model": model,
                    "effort": reasoning_effort.value,
                    "actor": actor_user_id,
                },
            )
        return RoleRouteSetting(
            role=role,
            provider=provider,
            model=model,
            reasoning_effort=reasoning_effort,
            source="workspace",
        )

    async def delete_workspace_role_route(self, workspace_id: str, role: ModelRole) -> bool:
        async with session_scope(self._factory) as db:
            res = await db.execute(
                text(
                    "DELETE FROM workspace_ai_role_routes WHERE workspace_id = :ws AND role = :role"
                ),
                {"ws": workspace_id, "role": role.value},
            )
            return bool(res.rowcount)  # type: ignore[attr-defined]

    async def list_project_role_routes(
        self, workspace_id: str, project_id: str
    ) -> list[RoleRouteSetting]:
        async with session_scope(self._factory) as db:
            rows = (
                await db.execute(
                    text(
                        """
                        SELECT role, provider, model, reasoning_effort
                        FROM project_ai_role_routes
                        WHERE workspace_id = :ws AND project_id = :proj
                        ORDER BY role ASC
                        """
                    ),
                    {"ws": workspace_id, "proj": project_id},
                )
            ).fetchall()
        return [
            RoleRouteSetting(
                role=ModelRole(str(r[0])),
                provider=str(r[1]),
                model=str(r[2]),
                reasoning_effort=ReasoningEffort(str(r[3] or "default")),
                source="project",
            )
            for r in rows
        ]

    async def set_project_role_route(
        self,
        *,
        workspace_id: str,
        project_id: str,
        role: ModelRole,
        provider: str,
        model: str,
        reasoning_effort: ReasoningEffort,
        actor_user_id: str | None,
    ) -> RoleRouteSetting:
        async with session_scope(self._factory) as db:
            await db.execute(
                text(
                    """
                    INSERT INTO project_ai_role_routes (
                        workspace_id, project_id, role, provider, model, reasoning_effort,
                        updated_by, updated_at
                    ) VALUES (:ws, :proj, :role, :provider, :model, :effort, :actor, now())
                    ON CONFLICT (workspace_id, project_id, role) DO UPDATE SET
                        provider = EXCLUDED.provider,
                        model = EXCLUDED.model,
                        reasoning_effort = EXCLUDED.reasoning_effort,
                        updated_by = EXCLUDED.updated_by,
                        updated_at = now()
                    """
                ),
                {
                    "ws": workspace_id,
                    "proj": project_id,
                    "role": role.value,
                    "provider": provider,
                    "model": model,
                    "effort": reasoning_effort.value,
                    "actor": actor_user_id,
                },
            )
        return RoleRouteSetting(
            role=role,
            provider=provider,
            model=model,
            reasoning_effort=reasoning_effort,
            source="project",
        )

    async def delete_project_role_route(
        self, workspace_id: str, project_id: str, role: ModelRole
    ) -> bool:
        async with session_scope(self._factory) as db:
            res = await db.execute(
                text(
                    "DELETE FROM project_ai_role_routes "
                    "WHERE workspace_id = :ws AND project_id = :proj AND role = :role"
                ),
                {"ws": workspace_id, "proj": project_id, "role": role.value},
            )
            return bool(res.rowcount)  # type: ignore[attr-defined]

    # --- Hosted AUP acceptances ---------------------------------------------------

    async def get_aup_acceptance(self, user_id: str, aup_version: str) -> datetime | None:
        async with session_scope(self._factory) as db:
            row = (
                await db.execute(
                    text(
                        "SELECT accepted_at FROM user_aup_acceptances "
                        "WHERE user_id = :uid AND aup_version = :ver"
                    ),
                    {"uid": user_id, "ver": aup_version},
                )
            ).first()
        return row[0] if row is not None else None

    async def record_aup_acceptance(self, user_id: str, aup_version: str) -> datetime:
        now = utcnow()
        async with session_scope(self._factory) as db:
            await db.execute(
                text(
                    """
                    INSERT INTO user_aup_acceptances (user_id, aup_version, accepted_at)
                    VALUES (:uid, :ver, :now)
                    ON CONFLICT (user_id, aup_version) DO NOTHING
                    """
                ),
                {"uid": user_id, "ver": aup_version, "now": now},
            )
        accepted = await self.get_aup_acceptance(user_id, aup_version)
        return accepted or now

    # --- Purge & KEK rotation -----------------------------------------------------

    async def delete_workspace(self, workspace_id: str) -> int:
        async with session_scope(self._factory) as db:
            r1 = await db.execute(
                text("DELETE FROM project_ai_role_routes WHERE workspace_id = :ws"),
                {"ws": workspace_id},
            )
            r2 = await db.execute(
                text("DELETE FROM workspace_ai_role_routes WHERE workspace_id = :ws"),
                {"ws": workspace_id},
            )
            r3 = await db.execute(
                text("DELETE FROM workspace_ai_endpoints WHERE workspace_id = :ws"),
                {"ws": workspace_id},
            )
            c1 = int(r1.rowcount or 0)  # type: ignore[attr-defined]
            c2 = int(r2.rowcount or 0)  # type: ignore[attr-defined]
            c3 = int(r3.rowcount or 0)  # type: ignore[attr-defined]
            return c1 + c2 + c3

    async def delete_project(self, workspace_id: str, project_id: str) -> int:
        async with session_scope(self._factory) as db:
            res = await db.execute(
                text(
                    "DELETE FROM project_ai_role_routes "
                    "WHERE workspace_id = :ws AND project_id = :proj"
                ),
                {"ws": workspace_id, "proj": project_id},
            )
            return int(res.rowcount or 0)  # type: ignore[attr-defined]

    async def key_versions(self) -> list[Any]:
        from backend.adapters.credentials import KeyVersionCount

        async with session_scope(self._factory) as db:
            rows = (
                await db.execute(
                    text(
                        """
                        SELECT key_version, COUNT(*)
                        FROM workspace_ai_endpoints
                        WHERE sealed_dek <> ''
                        GROUP BY key_version
                        ORDER BY key_version
                        """
                    )
                )
            ).fetchall()
        return [
            KeyVersionCount(key_version=int(r[0]), status="active", count=int(r[1])) for r in rows
        ]

    async def rekey(
        self,
        *,
        dry_run: bool = True,
        include_revoked: bool = False,
        audit_actor: str = "operator:rekey",
    ) -> Any:
        del include_revoked, audit_actor
        from backend.adapters.credentials import RekeyedCredential, RekeyReport

        report = RekeyReport(current_version=self._kek_version, dry_run=dry_run)
        async with session_scope(self._factory) as db:
            rows = (
                await db.execute(
                    text(
                        """
                        SELECT workspace_id, id, key_version, sealed_dek, sealed_secret
                        FROM workspace_ai_endpoints
                        WHERE sealed_dek <> ''
                        """
                    )
                )
            ).fetchall()
            for r in rows:
                ws_id, ep_id, ver_raw, sealed_dek, sealed_secret = r
                cred_id = f"custom_endpoint:{ws_id}:{ep_id}"
                report.examined += 1
                ver = int(ver_raw)
                if ver == self._kek_version:
                    report.already_current += 1
                    continue
                old_kek = self._keys().get(ver)
                if not old_kek:
                    report.missing_version.setdefault(ver, []).append(cred_id)
                    continue
                try:
                    nonce, ciphertext = str(sealed_secret).split(":", 1)
                    env = Envelope(
                        key_version=ver,
                        wrapped_dek=str(sealed_dek),
                        nonce=nonce,
                        ciphertext=ciphertext,
                    )
                    moved = rewrap_envelope(
                        env,
                        old_kek=old_kek,
                        new_kek=self._kek,
                        new_version=self._kek_version,
                    )
                    envelope_decrypt(moved, kek=self._kek)
                except (CryptoError, ValueError):
                    report.unopenable.append(cred_id)
                    continue
                report.rekeyed.append(
                    RekeyedCredential(
                        workspace_id=str(ws_id), credential_id=cred_id, from_version=ver
                    )
                )
                if not dry_run:
                    await db.execute(
                        text(
                            """
                            UPDATE workspace_ai_endpoints
                            SET key_version = :v, sealed_dek = :dek, updated_at = now()
                            WHERE workspace_id = :ws AND id = :id
                            """
                        ),
                        {
                            "v": moved.key_version,
                            "dek": moved.wrapped_dek,
                            "ws": ws_id,
                            "id": ep_id,
                        },
                    )
        return report

    async def verify(self, *, include_revoked: bool = False) -> Any:
        del include_revoked
        from backend.adapters.credentials import VerifyReport

        by_version = await self.key_versions()
        report = VerifyReport(
            current_version=self._kek_version,
            configured_versions=sorted(self._keys()),
            by_version=by_version,
        )
        async with session_scope(self._factory) as db:
            rows = (
                await db.execute(
                    text(
                        """
                        SELECT workspace_id, id, key_version, sealed_dek, sealed_secret
                        FROM workspace_ai_endpoints
                        WHERE sealed_dek <> ''
                        """
                    )
                )
            ).fetchall()
        for r in rows:
            ws_id, ep_id, ver_raw, sealed_dek, sealed_secret = r
            cred_id = f"custom_endpoint:{ws_id}:{ep_id}"
            report.checked += 1
            ver = int(ver_raw)
            kek = self._keys().get(ver)
            if not kek:
                report.missing_version.setdefault(ver, []).append(cred_id)
                continue
            try:
                nonce, ciphertext = str(sealed_secret).split(":", 1)
                envelope_decrypt(
                    Envelope(
                        key_version=ver,
                        wrapped_dek=str(sealed_dek),
                        nonce=nonce,
                        ciphertext=ciphertext,
                    ),
                    kek=kek,
                )
                report.opened += 1
            except (CryptoError, ValueError):
                report.unopenable.append(cred_id)
        return report


class InMemoryAiRoutingStore:
    """In-memory implementation for hermetic unit/application tests."""

    def __init__(self) -> None:
        self._endpoints: dict[tuple[str, str], tuple[CustomEndpoint, str]] = {}
        self._ws_roles: dict[tuple[str, ModelRole], RoleRouteSetting] = {}
        self._proj_roles: dict[tuple[str, str, ModelRole], RoleRouteSetting] = {}
        self._aup: dict[tuple[str, str], datetime] = {}

    async def list_endpoints(self, workspace_id: str) -> list[CustomEndpoint]:
        items = [ep for (ws, _), (ep, _) in self._endpoints.items() if ws == workspace_id]
        items.sort(key=lambda e: (e.created_at, e.id))
        return items

    async def get_endpoint(self, workspace_id: str, endpoint_id: str) -> CustomEndpoint | None:
        pair = self._endpoints.get((workspace_id, endpoint_id))
        return pair[0] if pair is not None else None

    async def create_endpoint(
        self,
        *,
        workspace_id: str,
        endpoint_id: str,
        label: str,
        base_url: str,
        structured_mode: str,
        supports_images: bool,
        supports_streaming: bool,
        api_key: str | None,
        actor_user_id: str | None,
    ) -> CustomEndpoint:
        del actor_user_id
        now = utcnow()
        secret = api_key or ""
        ep = CustomEndpoint(
            id=endpoint_id,
            workspace_id=workspace_id,
            label=label,
            base_url=base_url,
            structured_mode=structured_mode,
            supports_images=supports_images,
            supports_streaming=supports_streaming,
            has_api_key=bool(secret),
            key_hint=_hint(secret) if secret else "",
            key_version=1,
            created_at=now,
            updated_at=now,
        )
        self._endpoints[(workspace_id, endpoint_id)] = (ep, secret)
        return ep

    async def update_endpoint(
        self,
        *,
        workspace_id: str,
        endpoint_id: str,
        label: str,
        base_url: str,
        structured_mode: str,
        supports_images: bool,
        supports_streaming: bool,
        api_key: str | None = None,
        clear_api_key: bool = False,
    ) -> CustomEndpoint | None:
        pair = self._endpoints.get((workspace_id, endpoint_id))
        if pair is None:
            return None
        existing, existing_secret = pair
        if not clear_api_key and not api_key:
            _check_key_destination(existing.base_url, base_url, bool(existing_secret))
        secret = "" if clear_api_key else (api_key if api_key else existing_secret)
        updated = existing.model_copy(
            update={
                "label": label,
                "base_url": base_url,
                "structured_mode": structured_mode,
                "supports_images": supports_images,
                "supports_streaming": supports_streaming,
                "has_api_key": bool(secret),
                "key_hint": _hint(secret) if secret else "",
                "updated_at": utcnow(),
            }
        )
        self._endpoints[(workspace_id, endpoint_id)] = (updated, secret)
        return updated

    async def delete_endpoint(self, workspace_id: str, endpoint_id: str) -> bool:
        removed = self._endpoints.pop((workspace_id, endpoint_id), None) is not None
        prov = f"custom:{endpoint_id}"
        for ws_key in [
            k for k, v in self._ws_roles.items() if k[0] == workspace_id and v.provider == prov
        ]:
            del self._ws_roles[ws_key]
        for proj_key in [
            k for k, v in self._proj_roles.items() if k[0] == workspace_id and v.provider == prov
        ]:
            del self._proj_roles[proj_key]
        return removed

    async def resolve_endpoint_secret(
        self, workspace_id: str, endpoint_id: str
    ) -> tuple[CustomEndpoint, str] | None:
        return self._endpoints.get((workspace_id, endpoint_id))

    async def list_workspace_role_routes(self, workspace_id: str) -> list[RoleRouteSetting]:
        return [v for (ws, _), v in self._ws_roles.items() if ws == workspace_id]

    async def set_workspace_role_route(
        self,
        *,
        workspace_id: str,
        role: ModelRole,
        provider: str,
        model: str,
        reasoning_effort: ReasoningEffort,
        actor_user_id: str | None,
    ) -> RoleRouteSetting:
        del actor_user_id
        item = RoleRouteSetting(
            role=role,
            provider=provider,
            model=model,
            reasoning_effort=reasoning_effort,
            source="workspace",
        )
        self._ws_roles[(workspace_id, role)] = item
        return item

    async def delete_workspace_role_route(self, workspace_id: str, role: ModelRole) -> bool:
        return self._ws_roles.pop((workspace_id, role), None) is not None

    async def list_project_role_routes(
        self, workspace_id: str, project_id: str
    ) -> list[RoleRouteSetting]:
        return [
            v
            for (ws, proj, _), v in self._proj_roles.items()
            if ws == workspace_id and proj == project_id
        ]

    async def set_project_role_route(
        self,
        *,
        workspace_id: str,
        project_id: str,
        role: ModelRole,
        provider: str,
        model: str,
        reasoning_effort: ReasoningEffort,
        actor_user_id: str | None,
    ) -> RoleRouteSetting:
        del actor_user_id
        item = RoleRouteSetting(
            role=role,
            provider=provider,
            model=model,
            reasoning_effort=reasoning_effort,
            source="project",
        )
        self._proj_roles[(workspace_id, project_id, role)] = item
        return item

    async def delete_project_role_route(
        self, workspace_id: str, project_id: str, role: ModelRole
    ) -> bool:
        return self._proj_roles.pop((workspace_id, project_id, role), None) is not None

    async def get_aup_acceptance(self, user_id: str, aup_version: str) -> datetime | None:
        return self._aup.get((user_id, aup_version))

    async def record_aup_acceptance(self, user_id: str, aup_version: str) -> datetime:
        existing = self._aup.get((user_id, aup_version))
        if existing is not None:
            return existing
        now = utcnow()
        self._aup[(user_id, aup_version)] = now
        return now

    async def delete_workspace(self, workspace_id: str) -> int:
        count = 0
        for ep_key in [k for k in self._endpoints if k[0] == workspace_id]:
            del self._endpoints[ep_key]
            count += 1
        for ws_key in [k for k in self._ws_roles if k[0] == workspace_id]:
            del self._ws_roles[ws_key]
            count += 1
        for proj_key in [k for k in self._proj_roles if k[0] == workspace_id]:
            del self._proj_roles[proj_key]
            count += 1
        return count

    async def delete_project(self, workspace_id: str, project_id: str) -> int:
        count = 0
        for k in [k for k in self._proj_roles if k[0] == workspace_id and k[1] == project_id]:
            del self._proj_roles[k]
            count += 1
        return count


__all__ = ["InMemoryAiRoutingStore", "PostgresAiRoutingStore"]
