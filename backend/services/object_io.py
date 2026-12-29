"""Async thread-pool bridge for synchronous ``ObjectStorePort`` implementations (SLOP-048).

Both ``FilesystemObjectStore`` (disk I/O) and ``EncryptedR2ObjectStore`` (blocking
``httpx.Client`` + AES-GCM crypto + psycopg) perform synchronous I/O. Async services
should route calls through these helpers so the FastAPI event loop never stalls.
"""

from __future__ import annotations

import asyncio
import base64
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from backend.domain.objects import ObjectStat
    from backend.ports import ObjectStorePort


def decode_bytes(raw: Any) -> bytes:
    """Decode raw bytes or a validated base64 string, returning empty bytes on invalid input."""
    if isinstance(raw, (bytes, bytearray)):
        return bytes(raw)
    if isinstance(raw, str) and raw:
        try:
            return base64.b64decode(raw, validate=True)
        except ValueError:
            return b""
    return b""


async def object_put(
    objects: ObjectStorePort,
    data: bytes,
    *,
    workspace_id: str,
    project_id: str,
    content_type: str,
) -> ObjectStat:
    return await asyncio.to_thread(
        objects.put,
        data,
        workspace_id=workspace_id,
        project_id=project_id,
        content_type=content_type,
    )


async def object_open(
    objects: ObjectStorePort,
    key: str,
    *,
    workspace_id: str,
    project_id: str,
) -> bytes:
    return await asyncio.to_thread(
        objects.open,
        key,
        workspace_id=workspace_id,
        project_id=project_id,
    )


async def object_stat(
    objects: ObjectStorePort,
    key: str,
    *,
    workspace_id: str,
    project_id: str,
) -> ObjectStat | None:
    return await asyncio.to_thread(
        objects.stat,
        key,
        workspace_id=workspace_id,
        project_id=project_id,
    )


async def object_delete(
    objects: ObjectStorePort,
    key: str,
    *,
    workspace_id: str,
    project_id: str,
) -> bool:
    return await asyncio.to_thread(
        objects.delete,
        key,
        workspace_id=workspace_id,
        project_id=project_id,
    )


async def object_list(
    objects: ObjectStorePort,
    *,
    workspace_id: str,
    project_id: str,
) -> list[ObjectStat]:
    return await asyncio.to_thread(
        lambda: list(objects.list_objects(workspace_id=workspace_id, project_id=project_id))
    )


__all__ = [
    "decode_bytes",
    "object_delete",
    "object_list",
    "object_open",
    "object_put",
    "object_stat",
]
