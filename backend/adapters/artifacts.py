from __future__ import annotations

from pathlib import Path

from backend.adapters.storage_paths import safe_storage_component


def _safe_component(value: str) -> str:
    return safe_storage_component(value, label="artifact")


class NullArtifactStore:
    """No-op debug artifact store; safe for read-only workflows and non-development envs."""

    def save(self, key: str, payload: str, *, workspace_id: str, project_id: str) -> None:
        return None

    def load(self, key: str, *, workspace_id: str, project_id: str) -> str | None:
        return None

    def delete_workspace(self, *, workspace_id: str) -> int:
        return 0

    def delete_project(self, *, workspace_id: str, project_id: str) -> int:
        return 0


class FilesystemArtifactStore:
    """Debug artifact store namespaced by workspace and project, with traversal guards."""

    def __init__(self, directory: str) -> None:
        self._directory = Path(directory)

    def _path(self, key: str, workspace_id: str, project_id: str) -> Path:
        return (
            self._directory
            / _safe_component(workspace_id)
            / _safe_component(project_id)
            / _safe_component(key)
        )

    def save(self, key: str, payload: str, *, workspace_id: str, project_id: str) -> None:
        path = self._path(key, workspace_id, project_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(payload, encoding="utf-8")

    def load(self, key: str, *, workspace_id: str, project_id: str) -> str | None:
        path = self._path(key, workspace_id, project_id)
        if not path.exists():
            return None
        return path.read_text(encoding="utf-8")

    def delete_workspace(self, *, workspace_id: str) -> int:
        import shutil

        root = self._directory / _safe_component(workspace_id)
        if not root.exists():
            return 0
        removed = sum(1 for child in root.rglob("*") if child.is_file())
        shutil.rmtree(root)
        return removed

    def delete_project(self, *, workspace_id: str, project_id: str) -> int:
        import shutil

        root = self._directory / _safe_component(workspace_id) / _safe_component(project_id)
        if not root.exists():
            return 0
        removed = sum(1 for child in root.rglob("*") if child.is_file())
        shutil.rmtree(root)
        return removed
