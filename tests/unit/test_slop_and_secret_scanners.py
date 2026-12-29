"""Regression tests for CI slop/secret scanners, purge table coverage, and hosted tenancy guards."""

from __future__ import annotations

import ast
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.adapters.canon_tables import CANON_PROJECT_TABLES
from backend.api.v1.gpu_settings import _authorize_workspace_admin
from backend.domain.errors import ForbiddenError
from backend.domain.identity import AccessScope, AuthMode
from backend.domain.tenancy import Permission
from backend.seed.tenancy import _EXTRA_RESET_TABLES
from backend.services.research_service import ResearchService
from scripts.ci import secret_scan, slop_scan

pytestmark = pytest.mark.unit


# ----------------------------------------------------------------- secret_scan


def test_secret_scan_blocks_angle_bracket_placeholder_bypass() -> None:
    """HTML tags or `<` comparisons on the same line must never disable secret detection."""
    fake_openai = "sk-" + "A1b2C3d4E5f6G7h8I9j0K1l2"
    html_line = f'<input type="password" value="{fake_openai}" />'
    findings = secret_scan.scan_text(html_line)
    assert len(findings) == 1
    assert findings[0][0] == "openai_key"
    assert findings[0][1] == 1

    comparison_line = f"if len(token) < 64 and token == '{fake_openai}': pass"
    assert len(secret_scan.scan_text(comparison_line)) == 1

    # Explicit placeholder tokens like <API_KEY> stay exempt when inside a placeholder line.
    assert secret_scan.scan_text("OPENAI_API_KEY=<YOUR_API_KEY>") == []


def test_secret_scan_allowlist_does_not_skip_substring_tests_paths() -> None:
    """Only paths rooted under `tests/` are allowlisted; paths containing 'tests/' elsewhere are scanned."""
    assert secret_scan.is_allowlisted("tests/unit/test_auth.py") is True
    assert secret_scan.is_allowlisted("./tests/doubles.py") is True
    assert secret_scan.is_allowlisted(".env.example") is True
    assert secret_scan.is_allowlisted("./.env.example") is True
    assert secret_scan.is_allowlisted("backend/contests/secrets.py") is False
    assert secret_scan.is_allowlisted("backend/protests/config.py") is False
    assert secret_scan.is_allowlisted("frontend/src/tests/leak.ts") is False


# ------------------------------------------------------------------- slop_scan


def test_slop_scan_reports_zero_hard_findings() -> None:
    """The CI slop scanner must report zero hard-gate findings across the repository."""
    hard = [f for f in slop_scan.scan_repository() if f.severity == "hard"]
    assert hard == [], "Hard slop findings detected:\n" + "\n".join(
        f"  [{f.rule_id}] {f.path}:{f.line}: {f.message}" for f in hard
    )


# --------------------------------------------------------------- SLOP-044 guard


def _extract_upgrade_sql_chunks(path: Path) -> list[str]:
    """Return every SQL string literal (including joined f-string chunks) inside `upgrade()`."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    chunks: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "upgrade":
            for sub in ast.walk(node):
                if isinstance(sub, ast.JoinedStr):
                    parts = [
                        val.value
                        for val in sub.values
                        if isinstance(val, ast.Constant) and isinstance(val.value, str)
                    ]
                    if parts:
                        chunks.append(" ".join(parts))
                elif isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                    chunks.append(sub.value)
    return chunks


def test_every_migrated_project_table_is_registered_for_purge_and_reset() -> None:
    """SLOP-044: every active migration table with `project_id` must be covered by deletion/reset."""
    create_re = re.compile(r"CREATE\s+TABLE(?:\s+IF\s+NOT\s+EXISTS)?\s+([a-zA-Z0-9_]+)\s*\(", re.I)
    drop_re = re.compile(r"DROP\s+TABLE(?:\s+IF\s+EXISTS)?\s+([a-zA-Z0-9_]+)", re.I)
    alter_add_proj_re = re.compile(
        r"ALTER\s+TABLE\s+([a-zA-Z0-9_]+)\s+ADD\s+COLUMN(?:\s+IF\s+NOT\s+EXISTS)?\s+project_id\b",
        re.I,
    )

    migrations_dir = Path(__file__).resolve().parents[2] / "migrations" / "versions"
    created_with_project: set[str] = set()
    dropped: set[str] = set()

    for path in sorted(migrations_dir.glob("*.py")):
        for sql in _extract_upgrade_sql_chunks(path):
            for match in create_re.finditer(sql):
                table = match.group(1)
                if re.search(r"\bproject_id\b", sql[match.end() :]):
                    created_with_project.add(table)
            for match in alter_add_proj_re.finditer(sql):
                created_with_project.add(match.group(1))
            for match in drop_re.finditer(sql):
                dropped.add(match.group(1))

    active_project_tables = created_with_project - dropped
    assert len(active_project_tables) >= 80, "Expected to parse project-owned migration tables"
    # `projects` and `audit_events` are truncated directly in clear_tenancy alongside these lists.
    covered = set(CANON_PROJECT_TABLES) | set(_EXTRA_RESET_TABLES) | {"projects", "audit_events"}
    missing = sorted(active_project_tables - covered)
    assert missing == [], (
        "Migration tables with project_id missing from CANON_PROJECT_TABLES / _EXTRA_RESET_TABLES: "
        f"{missing}"
    )


# ----------------------------------------- Hosted TenancyService regressions


class _RecordingTenancy:
    """Minimal stand-in exposing only TenancyService's real `require_permission` method."""

    def __init__(self, *, allow: bool) -> None:
        self.allow = allow
        self.calls: list[tuple[AccessScope, str, Permission]] = []

    async def require_permission(
        self, scope: AccessScope, workspace_id: str, permission: Permission
    ) -> None:
        self.calls.append((scope, workspace_id, permission))
        if not self.allow:
            raise ForbiddenError("Permission denied")


@pytest.mark.asyncio
async def test_hosted_gpu_workspace_admin_uses_require_permission() -> None:
    """Regression: hosted workspace GPU routes must call TenancyService.require_permission."""
    scope = AccessScope(actor_user_id="usr_1", auth_mode=AuthMode.HOSTED, workspace_id="ws_1")

    allowed = _RecordingTenancy(allow=True)
    container = SimpleNamespace(
        settings=SimpleNamespace(is_hosted=True),
        tenancy_service=allowed,
    )
    await _authorize_workspace_admin(container, scope, "ws_1")  # type: ignore[arg-type]
    assert allowed.calls == [(scope, "ws_1", Permission.WORKSPACE_ADMIN)]

    denied = _RecordingTenancy(allow=False)
    denied_container = SimpleNamespace(
        settings=SimpleNamespace(is_hosted=True),
        tenancy_service=denied,
    )
    with pytest.raises(ForbiddenError):
        await _authorize_workspace_admin(denied_container, scope, "ws_1")  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_hosted_research_workspace_settings_uses_require_permission() -> None:
    """Regression: hosted ResearchService workspace auth must call TenancyService.require_permission."""
    scope = AccessScope(actor_user_id="usr_1", auth_mode=AuthMode.HOSTED, workspace_id="ws_1")

    class _DummyStore:
        async def get_workspace_settings(self, workspace_id: str) -> dict[str, str]:
            return {"workspace_id": workspace_id}

    allowed = _RecordingTenancy(allow=True)
    svc = ResearchService(store=_DummyStore(), adapter=None, tenancy=allowed, local_mode=False)
    res = await svc.workspace_settings(scope, "ws_1")
    assert res == {"workspace_id": "ws_1"}
    assert allowed.calls == [(scope, "ws_1", Permission.PROJECT_READ)]

    denied = _RecordingTenancy(allow=False)
    denied_svc = ResearchService(
        store=_DummyStore(), adapter=None, tenancy=denied, local_mode=False
    )
    with pytest.raises(ForbiddenError):
        await denied_svc.workspace_settings(scope, "ws_1")
