"""Unit tests for EncryptedR2ObjectStore and ObjectTransferService (ADR-026)."""

from __future__ import annotations

import base64
import hashlib
from urllib.parse import urlsplit

import httpx
import pytest

from backend.adapters.objects_r2 import (
    EncryptedR2ObjectStore,
    InMemoryObjectEnvelopeStore,
    ObjectTransferService,
)
from backend.core.config import Settings
from backend.core.crypto import (
    CHUNK_MAGIC,
    decrypt_object_bytes,
    encrypt_object_bytes,
    generate_kek,
)
from backend.domain.objects import ObjectNotFound, ObjectStoreError
from tests.doubles import InMemoryObjectStore

pytestmark = pytest.mark.unit


class FakeS3Transport(httpx.BaseTransport):
    """In-memory S3/R2 HTTP transport checking SigV4 headers and storing raw ciphertext."""

    def __init__(self) -> None:
        self.blobs: dict[str, bytes] = {}
        self.requests: list[tuple[str, str]] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.lstrip("/")
        self.requests.append((request.method, path))
        auth = request.headers.get("authorization", "")
        query = request.url.query.decode("utf-8") if request.url.query else ""
        if "AWS4-HMAC-SHA256" not in auth and "X-Amz-Signature=" not in query:
            return httpx.Response(403, text="unsigned")

        if request.method == "PUT":
            self.blobs[path] = request.read()
            return httpx.Response(200)
        if request.method == "GET" and "list-type=2" in query:
            prefix = dict(p.split("=", 1) for p in query.split("&") if "=" in p).get("prefix", "")
            prefix = httpx.URL(f"/?p={prefix}").params["p"]
            items = "".join(
                f"<Contents><Key>{k.split('/', 1)[1]}</Key></Contents>"
                for k in sorted(self.blobs)
                if k.split("/", 1)[1].startswith(prefix)
            )
            xml = f"<ListBucketResult>{items}</ListBucketResult>"
            return httpx.Response(200, text=xml, headers={"content-type": "application/xml"})
        if request.method == "GET":
            data = self.blobs.get(path)
            if data is None:
                return httpx.Response(404)
            return httpx.Response(200, content=data)
        if request.method == "HEAD":
            data = self.blobs.get(path)
            if data is None:
                return httpx.Response(404)
            return httpx.Response(200, headers={"content-length": str(len(data))})
        if request.method == "DELETE":
            self.blobs.pop(path, None)
            return httpx.Response(204)
        return httpx.Response(405)


def _store(kek: str | None = None, *, version: int = 1, previous: dict[int, str] | None = None):
    transport = FakeS3Transport()
    envelopes = InMemoryObjectEnvelopeStore()
    store = EncryptedR2ObjectStore(
        endpoint_url="https://acct.r2.cloudflarestorage.com",
        bucket="novel-test",
        access_key_id="key-id",
        secret_access_key="secret-key",
        envelopes=envelopes,
        kek=kek or generate_kek(),
        key_version=version,
        previous_keks=previous,
        transport=transport,
    )
    return store, envelopes, transport


def test_r2_stores_only_ciphertext_and_round_trips_plaintext() -> None:
    store, envelopes, transport = _store()
    png = b"\x89PNG\r\n\x1a\n" + b"portrait-pixels" * 400
    stat = store.put(png, workspace_id="ws_1", project_id="prj_1", content_type="image/png")

    assert stat.byte_length == len(png)
    assert stat.checksum == hashlib.sha256(png).hexdigest()
    assert len(transport.blobs) == 1
    remote_key, stored = next(iter(transport.blobs.items()))
    assert remote_key == f"novel-test/ws_1/prj_1/{stat.key}"
    assert stored.startswith(CHUNK_MAGIC)
    assert b"\x89PNG" not in stored
    assert b"portrait-pixels" not in stored

    assert store.open(stat.key, workspace_id="ws_1", project_id="prj_1") == png
    assert store.verify_checksum(stat.key, workspace_id="ws_1", project_id="prj_1") is True
    assert store.stat(stat.key, workspace_id="ws_2", project_id="prj_1") is None
    with pytest.raises(ObjectNotFound):
        store.open(stat.key, workspace_id="ws_2", project_id="prj_1")

    assert store.delete(stat.key, workspace_id="ws_1", project_id="prj_1") is True
    assert len(transport.blobs) == 0
    assert envelopes.list_project("ws_1", "prj_1") == []


def test_r2_rejects_ciphertext_tampering_and_rekey_preserves_readability() -> None:
    old_kek = generate_kek()
    new_kek = generate_kek()
    store, envelopes, transport = _store(old_kek, version=1)
    stat = store.put(b"secret manuscript bytes", workspace_id="ws_1", project_id="prj_1")

    # Rekey DEK without touching stored R2 bytes.
    before_blob = dict(transport.blobs)
    report = envelopes.rekey(
        current_kek=new_kek, current_version=2, previous_keks={1: old_kek}, dry_run=False
    )
    assert report.ok and len(report.rekeyed) == 1
    assert transport.blobs == before_blob

    rotated, _, _ = _store(new_kek, version=2, previous={})
    rotated._envelopes = envelopes
    rotated._transport = transport
    assert rotated.open(stat.key, workspace_id="ws_1", project_id="prj_1") == (
        b"secret manuscript bytes"
    )

    # Tamper with ciphertext in R2.
    path = f"novel-test/ws_1/prj_1/{stat.key}"
    corrupt = bytearray(transport.blobs[path])
    corrupt[-1] ^= 0xFF
    transport.blobs[path] = bytes(corrupt)
    with pytest.raises(ObjectStoreError):
        rotated.open(stat.key, workspace_id="ws_1", project_id="prj_1")
    assert rotated.verify_checksum(stat.key, workspace_id="ws_1", project_id="prj_1") is False


def test_r2_presigned_transfer_descriptor_exposes_no_master_kek() -> None:
    kek = generate_kek()
    store, _envelopes, transport = _store(kek)
    svc = ObjectTransferService(objects=store, ttl_seconds=600)

    put_desc, put_dek = svc.mint_upload(
        workspace_id="ws_1", project_id="prj_1", content_type="image/png"
    )
    assert put_desc.mode == "r2_presigned"
    assert kek not in str(put_desc.to_dict())
    assert "secret-key" not in put_desc.url
    assert urlsplit(put_desc.url).scheme == "https"

    # Simulate GPU encrypting and uploading directly to R2.
    raw = b"\x89PNG\r\ngenerated"
    ciphertext = encrypt_object_bytes(
        raw,
        dek=base64.urlsafe_b64decode(put_desc.dek_b64.encode()),
        workspace_id=put_desc.workspace_id,
        project_id=put_desc.project_id,
        object_key=put_desc.object_key,
    )
    with httpx.Client(transport=transport) as client:
        resp = client.put(put_desc.url, content=ciphertext)
        assert resp.status_code == 200

    stat = store.register_uploaded_ciphertext(
        workspace_id="ws_1",
        project_id="prj_1",
        object_key=put_desc.object_key,
        content_type="image/png",
        dek=put_dek,
        plaintext_bytes=len(raw),
        plaintext_sha256=hashlib.sha256(raw).hexdigest(),
        ciphertext_bytes=len(ciphertext),
        ciphertext_sha256=hashlib.sha256(ciphertext).hexdigest(),
    )
    assert store.open(stat.key, workspace_id="ws_1", project_id="prj_1") == raw

    get_desc = svc.mint_download(workspace_id="ws_1", project_id="prj_1", object_key=stat.key)
    with httpx.Client(transport=transport) as client:
        dl = client.get(get_desc.url)
        assert dl.status_code == 200
    assert (
        decrypt_object_bytes(
            dl.content,
            dek=base64.urlsafe_b64decode(get_desc.dek_b64.encode()),
            workspace_id=get_desc.workspace_id,
            project_id=get_desc.project_id,
            object_key=get_desc.object_key,
        )
        == raw
    )


def test_filesystem_transfer_fallback_encrypts_and_is_single_use() -> None:
    objects = InMemoryObjectStore()
    svc = ObjectTransferService(objects=objects, core_base_url="http://127.0.0.1:8000")
    stat = objects.put(b"ref-bytes", workspace_id="ws_1", project_id="prj_1")
    dl = svc.mint_download(workspace_id="ws_1", project_id="prj_1", object_key=stat.key)
    token = dl.url.rsplit("/", 1)[-1]
    ciphertext = svc.fulfill_download(token)
    assert b"ref-bytes" not in ciphertext
    assert (
        decrypt_object_bytes(
            ciphertext,
            dek=base64.urlsafe_b64decode(dl.dek_b64.encode()),
            workspace_id="ws_1",
            project_id="prj_1",
            object_key=stat.key,
        )
        == b"ref-bytes"
    )
    with pytest.raises(ObjectNotFound):
        svc.fulfill_download(token)

    up, _dek = svc.mint_upload(workspace_id="ws_1", project_id="prj_1", content_type="image/png")
    up_tok = up.url.rsplit("/", 1)[-1]
    up_cipher = encrypt_object_bytes(
        b"gpu-png",
        dek=base64.urlsafe_b64decode(up.dek_b64.encode()),
        workspace_id="ws_1",
        project_id="prj_1",
        object_key=up.object_key,
    )
    saved = svc.fulfill_upload(up_tok, up_cipher)
    assert objects.open(saved.key, workspace_id="ws_1", project_id="prj_1") == b"gpu-png"


def test_r2_settings_fail_closed_when_incomplete() -> None:
    with pytest.raises(ValueError, match="OBJECT_STORE_BACKEND=r2 requires configuration"):
        Settings(_env_file=None, OBJECT_STORE_BACKEND="r2")  # type: ignore[call-arg]
