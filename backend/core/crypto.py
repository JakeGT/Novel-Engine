"""Envelope encryption for user-supplied provider credentials.

A key-encryption key (KEK) from configuration wraps a per-credential data key
(DEK); the DEK encrypts the credential with AES-256-GCM. Only ciphertext and the
wrapped DEK are persisted. The key version is recorded so KEKs can rotate.
"""

from __future__ import annotations

import base64
import hashlib
import os
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

NONCE_BYTES = 12
KEK_BYTES = 32


class CryptoError(RuntimeError):
    """Raised when a key cannot be encoded/decoded or a ciphertext fails to decrypt."""


@dataclass(frozen=True)
class Envelope:
    key_version: int
    wrapped_dek: str
    nonce: str
    ciphertext: str


def generate_kek() -> str:
    """Generate a new base64url-encoded 256-bit KEK (for operators/runbooks)."""
    return base64.urlsafe_b64encode(os.urandom(KEK_BYTES)).decode()


def _decode_kek(kek: str) -> bytes:
    try:
        raw = base64.urlsafe_b64decode(kek.encode())
    except Exception as error:  # noqa: BLE001 - normalize any decode failure
        raise CryptoError("CREDENTIAL_KEK is not valid base64") from error
    if len(raw) != KEK_BYTES:
        raise CryptoError("CREDENTIAL_KEK must decode to exactly 32 bytes")
    return raw


def check_kek(kek: str) -> None:
    """Raise ``CryptoError`` unless ``kek`` is a usable key (32 bytes, URL-safe base64)."""
    _decode_kek(kek)


def key_fingerprint(plaintext: str) -> str:
    return hashlib.sha256(plaintext.encode("utf-8")).hexdigest()[:16]


def key_last4(plaintext: str) -> str:
    return plaintext[-4:]


def envelope_encrypt(plaintext: str, *, kek: str, key_version: int) -> Envelope:
    kek_bytes = _decode_kek(kek)
    dek = AESGCM.generate_key(bit_length=256)
    nonce = os.urandom(NONCE_BYTES)
    ciphertext = AESGCM(dek).encrypt(nonce, plaintext.encode("utf-8"), None)
    wrapped_nonce = os.urandom(NONCE_BYTES)
    wrapped_dek = AESGCM(kek_bytes).encrypt(wrapped_nonce, dek, None)
    return Envelope(
        key_version=key_version,
        wrapped_dek=base64.urlsafe_b64encode(wrapped_nonce + wrapped_dek).decode(),
        nonce=base64.urlsafe_b64encode(nonce).decode(),
        ciphertext=base64.urlsafe_b64encode(ciphertext).decode(),
    )


def envelope_decrypt(envelope: Envelope, *, kek: str) -> str:
    kek_bytes = _decode_kek(kek)
    try:
        wrapped = base64.urlsafe_b64decode(envelope.wrapped_dek.encode())
        dek = AESGCM(kek_bytes).decrypt(wrapped[:NONCE_BYTES], wrapped[NONCE_BYTES:], None)
        plaintext = AESGCM(dek).decrypt(
            base64.urlsafe_b64decode(envelope.nonce.encode()),
            base64.urlsafe_b64decode(envelope.ciphertext.encode()),
            None,
        )
    except Exception as error:  # noqa: BLE001 - normalize any AEAD failure
        raise CryptoError("credential decryption failed") from error
    return plaintext.decode("utf-8")


def rewrap_envelope(
    envelope: Envelope, *, old_kek: str, new_kek: str, new_version: int
) -> Envelope:
    """Lock an envelope's data key under a new KEK without touching the ciphertext.

    The data key is unwrapped with ``old_kek`` and checked against the ciphertext
    (AES-GCM authenticates it, so a wrong key or a damaged row fails here, before
    anything is written); it is then wrapped again with ``new_kek``. The secret
    itself is decrypted only for that check and never returned.
    """
    old_bytes = _decode_kek(old_kek)
    new_bytes = _decode_kek(new_kek)
    try:
        wrapped = base64.urlsafe_b64decode(envelope.wrapped_dek.encode())
        dek = AESGCM(old_bytes).decrypt(wrapped[:NONCE_BYTES], wrapped[NONCE_BYTES:], None)
        AESGCM(dek).decrypt(
            base64.urlsafe_b64decode(envelope.nonce.encode()),
            base64.urlsafe_b64decode(envelope.ciphertext.encode()),
            None,
        )
    except Exception as error:  # noqa: BLE001 - normalize any AEAD failure
        raise CryptoError("credential decryption failed") from error
    wrapped_nonce = os.urandom(NONCE_BYTES)
    rewrapped = AESGCM(new_bytes).encrypt(wrapped_nonce, dek, None)
    return Envelope(
        key_version=new_version,
        wrapped_dek=base64.urlsafe_b64encode(wrapped_nonce + rewrapped).decode(),
        nonce=envelope.nonce,
        ciphertext=envelope.ciphertext,
    )


# --- Chunked binary envelope encryption for objects and GPU transfers (ADR-026) ---

CHUNKED_FRAMING_VERSION = 1
CHUNK_MAGIC = b"NVLE1"
DEFAULT_CHUNK_SIZE = 4 * 1024 * 1024  # 4 MiB
HEADER_BYTES = len(CHUNK_MAGIC) + 4 + NONCE_BYTES  # 21 bytes
GCM_TAG_BYTES = 16


def generate_dek() -> bytes:
    """Generate a random 256-bit data encryption key for one stored object."""
    return AESGCM.generate_key(bit_length=256)


def wrap_dek(dek: bytes, *, kek: str) -> str:
    """Wrap a 32-byte binary DEK under a base64url 32-byte KEK using AES-256-GCM."""
    if len(dek) != KEK_BYTES:
        raise CryptoError("DEK must be exactly 32 bytes")
    kek_bytes = _decode_kek(kek)
    wrapped_nonce = os.urandom(NONCE_BYTES)
    wrapped = AESGCM(kek_bytes).encrypt(wrapped_nonce, dek, None)
    return base64.urlsafe_b64encode(wrapped_nonce + wrapped).decode()


def unwrap_dek(wrapped_dek: str, *, kek: str) -> bytes:
    """Unwrap a 32-byte binary DEK wrapped by ``wrap_dek``."""
    kek_bytes = _decode_kek(kek)
    try:
        raw = base64.urlsafe_b64decode(wrapped_dek.encode())
        if len(raw) < NONCE_BYTES + KEK_BYTES + GCM_TAG_BYTES:
            raise CryptoError("wrapped DEK is truncated")
        dek = AESGCM(kek_bytes).decrypt(raw[:NONCE_BYTES], raw[NONCE_BYTES:], None)
    except CryptoError:
        raise
    except Exception as error:  # noqa: BLE001 - normalize any decode/AEAD failure
        raise CryptoError("object DEK unwrap failed") from error
    if len(dek) != KEK_BYTES:
        raise CryptoError("unwrapped DEK has invalid length")
    return dek


def rewrap_dek(wrapped_dek: str, *, old_kek: str, new_kek: str) -> str:
    """Re-lock an object's DEK under a new KEK without touching object ciphertext."""
    dek = unwrap_dek(wrapped_dek, kek=old_kek)
    return wrap_dek(dek, kek=new_kek)


def chunk_nonce(base_nonce: bytes, index: int) -> bytes:
    """Derive a unique 12-byte GCM nonce for ``index`` from a random per-object base nonce."""
    if len(base_nonce) != NONCE_BYTES:
        raise CryptoError("base nonce must be exactly 12 bytes")
    if index < 0 or index >= (1 << 64):
        raise CryptoError("chunk index out of range")
    counter = int.from_bytes(base_nonce[4:], "big") ^ index
    return base_nonce[:4] + counter.to_bytes(8, "big")


def object_chunk_aad(
    *,
    workspace_id: str,
    project_id: str,
    object_key: str,
    chunk_index: int,
    is_final: bool,
) -> bytes:
    """Build AAD binding each encrypted chunk to tenant, object, order, and finality."""
    final_flag = 1 if is_final else 0
    return f"v{CHUNKED_FRAMING_VERSION}|{workspace_id}|{project_id}|{object_key}|{chunk_index}|{final_flag}".encode()


def encrypt_object_stream(
    chunks: Iterable[bytes],
    *,
    dek: bytes,
    workspace_id: str,
    project_id: str,
    object_key: str,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    base_nonce: bytes | None = None,
) -> Iterator[bytes]:
    """Encrypt an iterable of plaintext byte chunks into NVLE1 framed AES-256-GCM bytes."""
    if len(dek) != KEK_BYTES:
        raise CryptoError("DEK must be exactly 32 bytes")
    if chunk_size <= 0:
        raise CryptoError("chunk_size must be positive")
    nonce_base = base_nonce if base_nonce is not None else os.urandom(NONCE_BYTES)
    if len(nonce_base) != NONCE_BYTES:
        raise CryptoError("base nonce must be exactly 12 bytes")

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
            aad = object_chunk_aad(
                workspace_id=workspace_id,
                project_id=project_id,
                object_key=object_key,
                chunk_index=index,
                is_final=False,
            )
            sealed = aead.encrypt(chunk_nonce(nonce_base, index), raw, aad)
            yield len(sealed).to_bytes(4, "big") + sealed
            index += 1

    # Always emit a final chunk (even for empty objects) so AAD authenticates completion.
    final_raw = bytes(buffer)
    final_aad = object_chunk_aad(
        workspace_id=workspace_id,
        project_id=project_id,
        object_key=object_key,
        chunk_index=index,
        is_final=True,
    )
    final_sealed = aead.encrypt(chunk_nonce(nonce_base, index), final_raw, final_aad)
    yield len(final_sealed).to_bytes(4, "big") + final_sealed


def decrypt_object_stream(
    frames: Iterable[bytes],
    *,
    dek: bytes,
    workspace_id: str,
    project_id: str,
    object_key: str,
) -> Iterator[bytes]:
    """Decrypt NVLE1 framed AES-256-GCM bytes, rejecting tampering, reorder, or truncation."""
    if len(dek) != KEK_BYTES:
        raise CryptoError("DEK must be exactly 32 bytes")
    aead = AESGCM(dek)
    buffer = bytearray()
    header_parsed = False
    nonce_base = b""
    chunk_size = 0
    expected_frame_len: int | None = None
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
                    raise CryptoError("invalid encrypted object header")
                chunk_size = int.from_bytes(header[len(CHUNK_MAGIC) : len(CHUNK_MAGIC) + 4], "big")
                if chunk_size <= 0:
                    raise CryptoError("invalid encrypted object chunk size")
                nonce_base = header[len(CHUNK_MAGIC) + 4 :]
                header_parsed = True

            if expected_frame_len is None:
                if len(buffer) < 4:
                    break
                expected_frame_len = int.from_bytes(buffer[:4], "big")
                del buffer[:4]
                if expected_frame_len < GCM_TAG_BYTES or expected_frame_len > (
                    chunk_size + GCM_TAG_BYTES
                ):
                    raise CryptoError("invalid encrypted chunk length")

            if len(buffer) < expected_frame_len:
                break
            sealed = bytes(buffer[:expected_frame_len])
            del buffer[:expected_frame_len]
            expected_frame_len = None

            if saw_final:
                raise CryptoError("unexpected trailing chunk after final frame")

            # Full-sized frames are almost always non-final; shorter frames are always final.
            nonce = chunk_nonce(nonce_base, index)
            non_final_aad = object_chunk_aad(
                workspace_id=workspace_id,
                project_id=project_id,
                object_key=object_key,
                chunk_index=index,
                is_final=False,
            )
            final_aad = object_chunk_aad(
                workspace_id=workspace_id,
                project_id=project_id,
                object_key=object_key,
                chunk_index=index,
                is_final=True,
            )
            full_frame = len(sealed) == chunk_size + GCM_TAG_BYTES
            first_aad = non_final_aad if full_frame else final_aad
            second_aad = final_aad if full_frame else non_final_aad
            try:
                plaintext = aead.decrypt(nonce, sealed, first_aad)
                if not full_frame:
                    saw_final = True
            except Exception:
                try:
                    plaintext = aead.decrypt(nonce, sealed, second_aad)
                    if full_frame:
                        saw_final = True
                except Exception as error:  # noqa: BLE001 - normalize any AEAD failure
                    raise CryptoError("encrypted object authentication failed") from error
            index += 1
            if plaintext:
                yield plaintext

    if not header_parsed or not saw_final or expected_frame_len is not None or buffer:
        raise CryptoError("encrypted object stream is truncated or malformed")


def encrypt_object_bytes(
    data: bytes,
    *,
    dek: bytes,
    workspace_id: str,
    project_id: str,
    object_key: str,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    base_nonce: bytes | None = None,
) -> bytes:
    """Encrypt an in-memory object payload using NVLE1 chunked AES-256-GCM."""
    return b"".join(
        encrypt_object_stream(
            [data],
            dek=dek,
            workspace_id=workspace_id,
            project_id=project_id,
            object_key=object_key,
            chunk_size=chunk_size,
            base_nonce=base_nonce,
        )
    )


def decrypt_object_bytes(
    ciphertext: bytes,
    *,
    dek: bytes,
    workspace_id: str,
    project_id: str,
    object_key: str,
) -> bytes:
    """Decrypt an in-memory NVLE1 object payload."""
    return b"".join(
        decrypt_object_stream(
            [ciphertext],
            dek=dek,
            workspace_id=workspace_id,
            project_id=project_id,
            object_key=object_key,
        )
    )
