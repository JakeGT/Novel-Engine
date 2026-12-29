"""Unit tests for chunked binary AES-256-GCM envelope encryption (ADR-026)."""

from __future__ import annotations

import os

import pytest

from backend.core.crypto import (
    CHUNK_MAGIC,
    CryptoError,
    decrypt_object_bytes,
    decrypt_object_stream,
    encrypt_object_bytes,
    encrypt_object_stream,
    generate_dek,
    generate_kek,
    rewrap_dek,
    unwrap_dek,
    wrap_dek,
)

pytestmark = pytest.mark.unit


def test_dek_wrap_unwrap_and_rewrap_round_trip() -> None:
    old_kek = generate_kek()
    new_kek = generate_kek()
    dek = generate_dek()

    wrapped = wrap_dek(dek, kek=old_kek)
    assert unwrap_dek(wrapped, kek=old_kek) == dek
    with pytest.raises(CryptoError):
        unwrap_dek(wrapped, kek=new_kek)

    moved = rewrap_dek(wrapped, old_kek=old_kek, new_kek=new_kek)
    assert moved != wrapped
    assert unwrap_dek(moved, kek=new_kek) == dek
    with pytest.raises(CryptoError):
        unwrap_dek(moved, kek=old_kek)


@pytest.mark.parametrize("payload_len", [0, 1, 17, 1024, 1024 * 3 + 7])
def test_chunked_encryption_round_trips_across_sizes(payload_len: int) -> None:
    dek = generate_dek()
    data = os.urandom(payload_len)
    ciphertext = encrypt_object_bytes(
        data,
        dek=dek,
        workspace_id="ws_1",
        project_id="prj_1",
        object_key="obj_1",
        chunk_size=1024,
    )
    assert ciphertext.startswith(CHUNK_MAGIC)
    if len(data) >= 16:
        assert data not in ciphertext
    recovered = decrypt_object_bytes(
        ciphertext,
        dek=dek,
        workspace_id="ws_1",
        project_id="prj_1",
        object_key="obj_1",
    )
    assert recovered == data


def test_streaming_encryption_and_decryption_handles_arbitrary_splits() -> None:
    dek = generate_dek()
    data = b"PNG-secret-bytes-" * 1000
    raw_chunks = [data[i : i + 333] for i in range(0, len(data), 333)]
    ciphertext = b"".join(
        encrypt_object_stream(
            raw_chunks,
            dek=dek,
            workspace_id="ws_a",
            project_id="prj_a",
            object_key="k1",
            chunk_size=512,
        )
    )
    # Feed decryption one awkward slice size at a time.
    pieces = [ciphertext[i : i + 7] for i in range(0, len(ciphertext), 7)]
    recovered = b"".join(
        decrypt_object_stream(
            pieces,
            dek=dek,
            workspace_id="ws_a",
            project_id="prj_a",
            object_key="k1",
        )
    )
    assert recovered == data


def test_aad_rejects_cross_tenant_or_cross_object_substitution() -> None:
    dek = generate_dek()
    ciphertext = encrypt_object_bytes(
        b"\x89PNG\r\n\x1a\nsecret-portrait",
        dek=dek,
        workspace_id="ws_1",
        project_id="prj_1",
        object_key="obj_1",
        chunk_size=16,
    )
    for bad_ws, bad_prj, bad_key in [
        ("ws_2", "prj_1", "obj_1"),
        ("ws_1", "prj_2", "obj_1"),
        ("ws_1", "prj_1", "obj_2"),
    ]:
        with pytest.raises(CryptoError):
            decrypt_object_bytes(
                ciphertext,
                dek=dek,
                workspace_id=bad_ws,
                project_id=bad_prj,
                object_key=bad_key,
            )


def test_chunk_reorder_truncation_and_bitflip_are_rejected() -> None:
    dek = generate_dek()
    ciphertext = encrypt_object_bytes(
        b"A" * 100 + b"B" * 100 + b"C" * 50,
        dek=dek,
        workspace_id="ws_1",
        project_id="prj_1",
        object_key="obj_1",
        chunk_size=100,
    )
    # Bitflip near end.
    flipped = bytearray(ciphertext)
    flipped[-1] ^= 0x01
    with pytest.raises(CryptoError):
        decrypt_object_bytes(
            bytes(flipped), dek=dek, workspace_id="ws_1", project_id="prj_1", object_key="obj_1"
        )
    # Truncation.
    with pytest.raises(CryptoError):
        decrypt_object_bytes(
            ciphertext[:-10], dek=dek, workspace_id="ws_1", project_id="prj_1", object_key="obj_1"
        )
    # Swap first two frames.
    header = ciphertext[:21]
    f0_len = int.from_bytes(ciphertext[21:25], "big")
    f0 = ciphertext[21 : 25 + f0_len]
    rest = ciphertext[25 + f0_len :]
    f1_len = int.from_bytes(rest[:4], "big")
    f1 = rest[: 4 + f1_len]
    f2 = rest[4 + f1_len :]
    reordered = header + f1 + f0 + f2
    with pytest.raises(CryptoError):
        decrypt_object_bytes(
            reordered, dek=dek, workspace_id="ws_1", project_id="prj_1", object_key="obj_1"
        )
