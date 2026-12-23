"""Official MCP Python SDK server bindings and stateful Streamable HTTP + SSE session store (ADR-033)."""

from __future__ import annotations

import asyncio
import json
import secrets
import time
from dataclasses import dataclass, field
from typing import Any

import mcp.types as mcp_types
from mcp.server import Server

SESSION_TTL_SECONDS = 3600.0
MAX_SESSIONS = 512


@dataclass
class McpSession:
    session_id: str
    workspace_id: str
    key_id: str
    protocol_version: str
    created_at: float = field(default_factory=time.monotonic)
    last_seen: float = field(default_factory=time.monotonic)
    queue: asyncio.Queue[dict[str, Any]] = field(default_factory=lambda: asyncio.Queue(maxsize=128))


class McpSessionStore:
    """Bounded in-process registry of stateful Streamable HTTP + SSE MCP sessions."""

    def __init__(
        self, *, ttl_seconds: float = SESSION_TTL_SECONDS, max_sessions: int = MAX_SESSIONS
    ) -> None:
        self._ttl = ttl_seconds
        self._max = max_sessions
        self._sessions: dict[str, McpSession] = {}

    def _sweep(self) -> None:
        now = time.monotonic()
        expired = [sid for sid, s in self._sessions.items() if now - s.last_seen > self._ttl]
        for sid in expired:
            self._sessions.pop(sid, None)

    def create(self, *, workspace_id: str, key_id: str, protocol_version: str) -> McpSession:
        self._sweep()
        if len(self._sessions) >= self._max:
            oldest = min(self._sessions.values(), key=lambda s: s.last_seen)
            self._sessions.pop(oldest.session_id, None)
        sid = f"mcps_{secrets.token_urlsafe(24)}"
        session = McpSession(
            session_id=sid,
            workspace_id=workspace_id,
            key_id=key_id,
            protocol_version=protocol_version,
        )
        self._sessions[sid] = session
        return session

    def get(self, session_id: str, *, key_id: str, workspace_id: str) -> McpSession | None:
        self._sweep()
        session = self._sessions.get(session_id)
        if session is None:
            return None
        if session.key_id != key_id or session.workspace_id != workspace_id:
            return None
        session.last_seen = time.monotonic()
        return session

    def delete(self, session_id: str, *, key_id: str, workspace_id: str) -> bool:
        session = self._sessions.get(session_id)
        if session is None or session.key_id != key_id or session.workspace_id != workspace_id:
            return False
        self._sessions.pop(session_id, None)
        return True

    def push_event(self, session_id: str, payload: dict[str, Any]) -> None:
        session = self._sessions.get(session_id)
        if session is None:
            return
        try:
            session.queue.put_nowait(payload)
        except asyncio.QueueFull:
            pass


def format_progress_notification(
    progress_token: str | int,
    progress: float,
    total: float | None = None,
    message: str | None = None,
) -> dict[str, Any]:
    """Build a spec-compliant MCP ``notifications/progress`` JSON-RPC frame via ``mcp.types``."""
    params = mcp_types.ProgressNotificationParams(
        progress_token=progress_token,
        progress=progress,
        total=total,
        message=message,
    )
    notif = mcp_types.ProgressNotification(method="notifications/progress", params=params)
    data = notif.model_dump(mode="json", by_alias=True, exclude_none=True)
    return {"jsonrpc": "2.0", **data}


def format_sse_frame(payload: dict[str, Any], *, event: str = "message") -> bytes:
    """Serialize one JSON-RPC message as a Server-Sent Events (SSE) frame."""
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event}\ndata: {encoded}\n\n".encode()


def build_mcp_sdk_server(version: str = "0.1.0") -> Server:
    """Create the official ``mcp.server.Server`` descriptor for Novel Engine."""
    return Server("novel-engine", version=version)


DEFAULT_SESSIONS = McpSessionStore()

__all__ = [
    "DEFAULT_SESSIONS",
    "McpSession",
    "McpSessionStore",
    "build_mcp_sdk_server",
    "format_progress_notification",
    "format_sse_frame",
]
