"""Zero-KEK chunked AES-256-GCM transfer framing, ephemeral scratch, and LRU LoRA cache (ADR-026/028).

Byte-for-byte compatible with ``backend.core.crypto`` (``NVLE1`` framing) without importing
``backend.*`` so ``gpu_service/`` stays deployable as a standalone CUDA container.
"""

from __future__ import annotations

import hashlib
import os
import shutil
from collections import OrderedDict
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

CHUNKED_FRAMING_VERSION = 1
CHUNK_MAGIC = b"NVLE1"
DEFAULT_CHUNK_SIZE = 4 * 1024 * 1024
NONCE_BYTES = 12
KEK_BYTES = 32
HEADER_BYTES = len(CHUNK_MAGIC) + 4 + NONCE_BYTES
GCM_TAG_BYTES = 16


class TransferCryptoError(RuntimeError):
    """Raised when encrypted GPU transfer bytes fail validation or decryption."""


def _chunk_nonce(base_nonce: bytes, index: int) -> bytes:
    counter = int.from_bytes(base_nonce[4:], "big") ^ index
    return base_nonce[:4] + counter.to_bytes(8, "big")


def _aad(
    *, workspace_id: str, project_id: str, object_key: str, chunk_index: int, is_final: bool
) -> bytes:
    final_flag = 1 if is_final else 0
    return f"v{CHUNKED_FRAMING_VERSION}|{workspace_id}|{project_id}|{object_key}|{chunk_index}|{final_flag}".encode()


def encrypt_stream(
    chunks: Iterable[bytes],
    *,
    dek: bytes,
    workspace_id: str,
    project_id: str,
    object_key: str,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    base_nonce: bytes | None = None,
) -> Iterator[bytes]:
    if len(dek) != KEK_BYTES:
        raise TransferCryptoError("DEK must be exactly 32 bytes")
    if chunk_size <= 0:
        raise TransferCryptoError("chunk_size must be positive")
    nonce_base = base_nonce if base_nonce is not None else os.urandom(NONCE_BYTES)
    aead = AESGCM(dek)
    yield CHUNK_MAGIC + chunk_size.to_bytes(4, "big") + nonce_base

    buffer = bytearray()
    index = 0
    for incoming in chunks:
        if not incoming:
            continue
        buffer.extend(incoming)
        while len(buffer) > chunk_size:
            raw = bytes(buffer[:chunk_size])
            del buffer[:chunk_size]
            aad = _aad(
                workspace_id=workspace_id,
                project_id=project_id,
                object_key=object_key,
                chunk_index=index,
                is_final=False,
            )
            sealed = aead.encrypt(_chunk_nonce(nonce_base, index), raw, aad)
            yield len(sealed).to_bytes(4, "big") + sealed
            index += 1

    final_raw = bytes(buffer)
    final_aad = _aad(
        workspace_id=workspace_id,
        project_id=project_id,
        object_key=object_key,
        chunk_index=index,
        is_final=True,
    )
    final_sealed = aead.encrypt(_chunk_nonce(nonce_base, index), final_raw, final_aad)
    yield len(final_sealed).to_bytes(4, "big") + final_sealed


def decrypt_stream(
    frames: Iterable[bytes],
    *,
    dek: bytes,
    workspace_id: str,
    project_id: str,
    object_key: str,
) -> Iterator[bytes]:
    if len(dek) != KEK_BYTES:
        raise TransferCryptoError("DEK must be exactly 32 bytes")
    aead = AESGCM(dek)
    buffer = bytearray()
    header_parsed = False
    nonce_base = b""
    chunk_size = 0
    expected_len: int | None = None
    index = 0
    saw_final = False

    for piece in frames:
        if not piece:
            continue
        buffer.extend(piece)
        while True:
            if not header_parsed:
                if len(buffer) < HEADER_BYTES:
                    break
                header = bytes(buffer[:HEADER_BYTES])
                del buffer[:HEADER_BYTES]
                if header[: len(CHUNK_MAGIC)] != CHUNK_MAGIC:
                    raise TransferCryptoError("invalid encrypted header")
                chunk_size = int.from_bytes(header[len(CHUNK_MAGIC) : len(CHUNK_MAGIC) + 4], "big")
                if chunk_size <= 0:
                    raise TransferCryptoError("invalid chunk size")
                nonce_base = header[len(CHUNK_MAGIC) + 4 :]
                header_parsed = True

            if expected_len is None:
                if len(buffer) < 4:
                    break
                expected_len = int.from_bytes(buffer[:4], "big")
                del buffer[:4]
                if expected_len < GCM_TAG_BYTES or expected_len > chunk_size + GCM_TAG_BYTES:
                    raise TransferCryptoError("invalid frame length")

            if len(buffer) < expected_len:
                break
            sealed = bytes(buffer[:expected_len])
            del buffer[:expected_len]
            expected_len = None

            if saw_final:
                raise TransferCryptoError("unexpected trailing frame")

            nonce = _chunk_nonce(nonce_base, index)
            non_final_aad = _aad(
                workspace_id=workspace_id,
                project_id=project_id,
                object_key=object_key,
                chunk_index=index,
                is_final=False,
            )
            try:
                plain = aead.decrypt(nonce, sealed, non_final_aad)
            except InvalidTag:
                final_aad = _aad(
                    workspace_id=workspace_id,
                    project_id=project_id,
                    object_key=object_key,
                    chunk_index=index,
                    is_final=True,
                )
                try:
                    plain = aead.decrypt(nonce, sealed, final_aad)
                except InvalidTag as exc:
                    raise TransferCryptoError("ciphertext authentication failed") from exc
                saw_final = True
            yield plain
            index += 1

    if not header_parsed or not saw_final or buffer:
        raise TransferCryptoError("truncated encrypted object stream")


@contextmanager
def workspace_scratch(root: Path, workspace_id: str, job_id: str) -> Iterator[Path]:
    """Create an ephemeral tenant-isolated scratch dir and remove it on exit."""
    safe_ws = hashlib.sha256(workspace_id.encode("utf-8")).hexdigest()[:16]
    safe_job = "".join(c for c in job_id if c.isalnum() or c in ("-", "_"))[:64] or "job"
    path = root / safe_ws / safe_job
    path.mkdir(parents=True, exist_ok=True)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


class TenantLoraCache:
    """Tenant-isolated SHA-256 keyed LRU disk cache for LoRA weights."""

    def __init__(self, root: Path, *, max_bytes: int = 8 * 1024 * 1024 * 1024) -> None:
        self._root = root
        self._max_bytes = max(0, max_bytes)
        self._entries: OrderedDict[tuple[str, str], tuple[int, Path]] = OrderedDict()
        self._total_bytes = 0

    @staticmethod
    def _safe_key(sha256: str) -> str:
        if not sha256 or len(sha256) > 128 or not all(c.isalnum() or c in "-_" for c in sha256):
            raise TransferCryptoError("invalid LoRA cache key")
        return sha256

    def put(self, workspace_id: str, sha256: str, data: bytes) -> Path:
        safe_hash = self._safe_key(sha256)
        if len(data) > self._max_bytes:
            raise TransferCryptoError("LoRA artifact exceeds cache size limit")
        safe_ws = hashlib.sha256(workspace_id.encode("utf-8")).hexdigest()[:16]
        tenant_dir = self._root / safe_ws
        tenant_dir.mkdir(parents=True, exist_ok=True)
        path = tenant_dir / f"{safe_hash}.safetensors"
        path.write_bytes(data)
        entry_key = (workspace_id, safe_hash)
        if entry_key in self._entries:
            prev_len, _ = self._entries.pop(entry_key)
            self._total_bytes -= prev_len
        self._entries[entry_key] = (len(data), path)
        self._total_bytes += len(data)
        while self._total_bytes > self._max_bytes and self._entries:
            _, (sz, old_path) = self._entries.popitem(last=False)
            self._total_bytes -= sz
            old_path.unlink(missing_ok=True)
        return path

    def get(self, workspace_id: str, sha256: str) -> Path | None:
        entry_key = (workspace_id, sha256)
        item = self._entries.get(entry_key)
        if item is None or not item[1].exists():
            return None
        self._entries.move_to_end(entry_key)
        return item[1]

    def evict_workspace(self, workspace_id: str) -> int:
        removed = 0
        for key in [k for k in self._entries if k[0] == workspace_id]:
            sz, path = self._entries.pop(key)
            self._total_bytes -= sz
            path.unlink(missing_ok=True)
            removed += 1
        return removed


__all__ = [
    "CHUNKED_FRAMING_VERSION",
    "CHUNK_MAGIC",
    "DEFAULT_CHUNK_SIZE",
    "TenantLoraCache",
    "TransferCryptoError",
    "decrypt_stream",
    "encrypt_stream",
    "workspace_scratch",
]
