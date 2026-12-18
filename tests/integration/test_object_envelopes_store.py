"""Integration tests for PostgresObjectEnvelopeStore and migration 0064 (ADR-026)."""

from __future__ import annotations

import hashlib

import pytest

from backend.adapters.objects_r2 import ObjectEnvelope, PostgresObjectEnvelopeStore
from backend.core.crypto import generate_dek, generate_kek, unwrap_dek, wrap_dek

pytestmark = pytest.mark.integration


def test_object_envelope_store_crud_and_rekey(disposable_database) -> None:
    old_kek = generate_kek()
    new_kek = generate_kek()
    store = PostgresObjectEnvelopeStore(disposable_database.psycopg_dsn)
    dek = generate_dek()
    env = ObjectEnvelope(
        workspace_id="ws_env_1",
        project_id="prj_env_1",
        object_key="obj_001",
        content_type="image/webp",
        key_version=1,
        wrapped_dek=wrap_dek(dek, kek=old_kek),
        framing_version=1,
        chunk_size=4 * 1024 * 1024,
        plaintext_bytes=123,
        plaintext_sha256=hashlib.sha256(b"x" * 123).hexdigest(),
        ciphertext_bytes=160,
        ciphertext_sha256=hashlib.sha256(b"y" * 160).hexdigest(),
    )
    store.put(env)
    loaded = store.get("ws_env_1", "prj_env_1", "obj_001")
    assert loaded is not None and loaded.key_version == 1
    assert store.get("ws_env_2", "prj_env_1", "obj_001") is None

    dry = store.rekey(
        current_kek=new_kek, current_version=2, previous_keks={1: old_kek}, dry_run=True
    )
    assert dry.ok and len(dry.rekeyed) == 1
    assert store.get("ws_env_1", "prj_env_1", "obj_001").key_version == 1  # type: ignore[union-attr]

    applied = store.rekey(
        current_kek=new_kek, current_version=2, previous_keks={1: old_kek}, dry_run=False
    )
    assert applied.ok and len(applied.rekeyed) == 1
    after = store.get("ws_env_1", "prj_env_1", "obj_001")
    assert after is not None and after.key_version == 2
    assert unwrap_dek(after.wrapped_dek, kek=new_kek) == dek

    check = store.verify(current_kek=new_kek, current_version=2, previous_keks={})
    assert check.ok and check.opened == 1

    assert store.delete_project("ws_env_1", "prj_env_1") == 1
    assert store.list_project("ws_env_1", "prj_env_1") == []
