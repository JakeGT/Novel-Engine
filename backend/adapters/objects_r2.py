"""Client-side encrypted Cloudflare R2 object storage and transfer descriptors (ADR-026).

All bytes uploaded to R2 are encrypted client-side with chunked AES-256-GCM (NVLE1) using
a random per-object 256-bit DEK wrapped by ``OBJECT_STORAGE_KEK``. R2 keys are opaque
``<workspace_id>/<project_id>/<uuid7>`` paths carrying no filenames, titles, or story text.
AWS SigV4 signing and presigned URLs use the Python standard library + ``httpx`` (zero new
dependencies).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import secrets
import threading
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal
from urllib.parse import quote, urlsplit

import httpx
import psycopg

from backend.adapters.credentials import (
    KeyVersionCount,
    RekeyedCredential,
    RekeyReport,
    VerifyReport,
)
from backend.adapters.storage_paths import safe_storage_component as _safe_component
from backend.adapters.system import uuid7
from backend.core.crypto import (
    CHUNKED_FRAMING_VERSION,
    DEFAULT_CHUNK_SIZE,
    CryptoError,
    decrypt_object_bytes,
    encrypt_object_bytes,
    generate_dek,
    rewrap_dek,
    unwrap_dek,
    wrap_dek,
)
from backend.domain.identity import utcnow
from backend.domain.objects import ObjectNotFound, ObjectStat, ObjectStoreError

logger = logging.getLogger(__name__)

_EMPTY_HASH = hashlib.sha256(b"").hexdigest()
_UNSIGNED_PAYLOAD = "UNSIGNED-PAYLOAD"


def _hmac_sha256(key: bytes, message: str) -> bytes:
    return hmac.new(key, message.encode("utf-8"), hashlib.sha256).digest()


def _signing_key(secret_key: str, date_stamp: str, region: str, service: str = "s3") -> bytes:
    k_date = _hmac_sha256(f"AWS4{secret_key}".encode(), date_stamp)
    k_region = hmac.new(k_date, region.encode("utf-8"), hashlib.sha256).digest()
    k_service = hmac.new(k_region, service.encode("utf-8"), hashlib.sha256).digest()
    return hmac.new(k_service, b"aws4_request", hashlib.sha256).digest()


def _canonical_uri(path: str) -> str:
    if not path:
        return "/"
    return "/".join(quote(segment, safe="-_.~") for segment in path.split("/"))


def _canonical_query(params: dict[str, str]) -> str:
    return "&".join(
        f"{quote(k, safe='-_.~')}={quote(params[k], safe='-_.~')}" for k in sorted(params)
    )


def sign_s3_request(
    *,
    method: str,
    url: str,
    access_key_id: str,
    secret_access_key: str,
    region: str = "auto",
    payload: bytes = b"",
    extra_headers: dict[str, str] | None = None,
    now: datetime | None = None,
) -> dict[str, str]:
    """Compute AWS SigV4 request headers for an S3-compatible (Cloudflare R2) request."""
    parsed = urlsplit(url)
    host = parsed.netloc
    stamp = (now or datetime.now(UTC)).astimezone(UTC)
    amz_date = stamp.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = stamp.strftime("%Y%m%d")
    payload_hash = hashlib.sha256(payload).hexdigest()

    headers: dict[str, str] = {
        "host": host,
        "x-amz-date": amz_date,
        "x-amz-content-sha256": payload_hash,
    }
    for key, value in (extra_headers or {}).items():
        headers[key.lower()] = value.strip()

    sorted_names = sorted(headers)
    canonical_headers = "".join(f"{name}:{headers[name]}\n" for name in sorted_names)
    signed_headers = ";".join(sorted_names)

    query: dict[str, str] = {}
    if parsed.query:
        for pair in parsed.query.split("&"):
            if not pair:
                continue
            k, _, v = pair.partition("=")
            query[k] = v
    canonical_request = "\n".join(
        [
            method.upper(),
            _canonical_uri(parsed.path),
            _canonical_query(query),
            canonical_headers,
            signed_headers,
            payload_hash,
        ]
    )
    scope = f"{date_stamp}/{region}/s3/aws4_request"
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ]
    )
    sig_key = _signing_key(secret_access_key, date_stamp, region)
    signature = hmac.new(sig_key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

    out = {k: v for k, v in headers.items() if k != "host"}
    out["Authorization"] = (
        f"AWS4-HMAC-SHA256 Credential={access_key_id}/{scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )
    return out


def presign_s3_url(
    *,
    method: str,
    endpoint_url: str,
    bucket: str,
    object_path: str,
    access_key_id: str,
    secret_access_key: str,
    region: str = "auto",
    expires_seconds: int = 900,
    now: datetime | None = None,
) -> str:
    """Create a short-lived SigV4 presigned GET/PUT URL for an R2 object."""
    base = endpoint_url.rstrip("/")
    clean_path = object_path.lstrip("/")
    url = f"{base}/{quote(bucket, safe='-_.~')}/{_canonical_uri(clean_path)}"
    parsed = urlsplit(url)
    stamp = (now or datetime.now(UTC)).astimezone(UTC)
    amz_date = stamp.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = stamp.strftime("%Y%m%d")
    scope = f"{date_stamp}/{region}/s3/aws4_request"
    ttl = max(30, min(int(expires_seconds), 3600))
    params = {
        "X-Amz-Algorithm": "AWS4-HMAC-SHA256",
        "X-Amz-Credential": f"{access_key_id}/{scope}",
        "X-Amz-Date": amz_date,
        "X-Amz-Expires": str(ttl),
        "X-Amz-SignedHeaders": "host",
    }
    canonical_query = _canonical_query(params)
    canonical_request = "\n".join(
        [
            method.upper(),
            _canonical_uri(parsed.path),
            canonical_query,
            f"host:{parsed.netloc}\n",
            "host",
            _UNSIGNED_PAYLOAD,
        ]
    )
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ]
    )
    sig_key = _signing_key(secret_access_key, date_stamp, region)
    signature = hmac.new(sig_key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{url}?{canonical_query}&X-Amz-Signature={signature}"


@dataclass(frozen=True)
class ObjectEnvelope:
    workspace_id: str
    project_id: str
    object_key: str
    content_type: str
    key_version: int
    wrapped_dek: str
    framing_version: int
    chunk_size: int
    plaintext_bytes: int
    plaintext_sha256: str
    ciphertext_bytes: int
    ciphertext_sha256: str
    created_at: datetime = field(default_factory=utcnow)

    def to_stat(self) -> ObjectStat:
        return ObjectStat(
            key=self.object_key,
            workspace_id=self.workspace_id,
            project_id=self.project_id,
            content_type=self.content_type,
            byte_length=self.plaintext_bytes,
            checksum=self.plaintext_sha256,
            created_at=self.created_at,
        )


def _row_to_envelope(row: tuple[Any, ...]) -> ObjectEnvelope:
    return ObjectEnvelope(
        workspace_id=row[0],
        project_id=row[1],
        object_key=row[2],
        content_type=row[3],
        key_version=int(row[4]),
        wrapped_dek=row[5],
        framing_version=int(row[6]),
        chunk_size=int(row[7]),
        plaintext_bytes=int(row[8]),
        plaintext_sha256=row[9],
        ciphertext_bytes=int(row[10]),
        ciphertext_sha256=row[11],
        created_at=row[12],
    )


_ENVELOPE_COLS = (
    "workspace_id, project_id, object_key, content_type, key_version, wrapped_dek, "
    "framing_version, chunk_size, plaintext_bytes, plaintext_sha256, ciphertext_bytes, "
    "ciphertext_sha256, created_at"
)


class PostgresObjectEnvelopeStore:
    """PostgreSQL metadata ledger for client-side encrypted objects (ADR-026)."""

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    def put(self, envelope: ObjectEnvelope) -> None:
        with psycopg.connect(self._dsn) as conn:
            conn.execute(
                """
                INSERT INTO object_envelopes (
                    workspace_id, project_id, object_key, content_type, key_version,
                    wrapped_dek, framing_version, chunk_size, plaintext_bytes,
                    plaintext_sha256, ciphertext_bytes, ciphertext_sha256, created_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (workspace_id, project_id, object_key) DO UPDATE SET
                    content_type = EXCLUDED.content_type,
                    key_version = EXCLUDED.key_version,
                    wrapped_dek = EXCLUDED.wrapped_dek,
                    framing_version = EXCLUDED.framing_version,
                    chunk_size = EXCLUDED.chunk_size,
                    plaintext_bytes = EXCLUDED.plaintext_bytes,
                    plaintext_sha256 = EXCLUDED.plaintext_sha256,
                    ciphertext_bytes = EXCLUDED.ciphertext_bytes,
                    ciphertext_sha256 = EXCLUDED.ciphertext_sha256
                """,
                (
                    envelope.workspace_id,
                    envelope.project_id,
                    envelope.object_key,
                    envelope.content_type,
                    envelope.key_version,
                    envelope.wrapped_dek,
                    envelope.framing_version,
                    envelope.chunk_size,
                    envelope.plaintext_bytes,
                    envelope.plaintext_sha256,
                    envelope.ciphertext_bytes,
                    envelope.ciphertext_sha256,
                    envelope.created_at,
                ),
            )

    def get(self, workspace_id: str, project_id: str, object_key: str) -> ObjectEnvelope | None:
        with psycopg.connect(self._dsn) as conn:
            row = conn.execute(
                f"SELECT {_ENVELOPE_COLS} FROM object_envelopes "
                "WHERE workspace_id = %s AND project_id = %s AND object_key = %s",
                (workspace_id, project_id, object_key),
            ).fetchone()
        return _row_to_envelope(row) if row else None

    def delete(self, workspace_id: str, project_id: str, object_key: str) -> bool:
        with psycopg.connect(self._dsn) as conn:
            cur = conn.execute(
                "DELETE FROM object_envelopes "
                "WHERE workspace_id = %s AND project_id = %s AND object_key = %s",
                (workspace_id, project_id, object_key),
            )
            return cur.rowcount > 0

    def list_project(self, workspace_id: str, project_id: str) -> list[ObjectEnvelope]:
        with psycopg.connect(self._dsn) as conn:
            rows = conn.execute(
                f"SELECT {_ENVELOPE_COLS} FROM object_envelopes "
                "WHERE workspace_id = %s AND project_id = %s ORDER BY object_key",
                (workspace_id, project_id),
            ).fetchall()
        return [_row_to_envelope(r) for r in rows]

    def list_workspace_keys(self, workspace_id: str) -> list[tuple[str, str]]:
        with psycopg.connect(self._dsn) as conn:
            rows = conn.execute(
                "SELECT project_id, object_key FROM object_envelopes WHERE workspace_id = %s",
                (workspace_id,),
            ).fetchall()
        return [(r[0], r[1]) for r in rows]

    def delete_project(self, workspace_id: str, project_id: str) -> int:
        with psycopg.connect(self._dsn) as conn:
            cur = conn.execute(
                "DELETE FROM object_envelopes WHERE workspace_id = %s AND project_id = %s",
                (workspace_id, project_id),
            )
            return cur.rowcount

    def delete_workspace(self, workspace_id: str) -> int:
        with psycopg.connect(self._dsn) as conn:
            cur = conn.execute(
                "DELETE FROM object_envelopes WHERE workspace_id = %s",
                (workspace_id,),
            )
            return cur.rowcount

    def key_versions(self) -> list[KeyVersionCount]:
        with psycopg.connect(self._dsn) as conn:
            rows = conn.execute(
                "SELECT key_version, count(*) FROM object_envelopes "
                "GROUP BY key_version ORDER BY key_version"
            ).fetchall()
        return [KeyVersionCount(int(r[0]), "active_object", int(r[1])) for r in rows]

    def rekey(
        self,
        *,
        current_kek: str,
        current_version: int,
        previous_keks: dict[int, str],
        dry_run: bool = True,
    ) -> RekeyReport:
        keks = {**previous_keks, current_version: current_kek}
        report = RekeyReport(current_version=current_version, dry_run=dry_run)
        with psycopg.connect(self._dsn) as conn:
            rows = conn.execute(
                "SELECT workspace_id, project_id, object_key, key_version, wrapped_dek "
                "FROM object_envelopes ORDER BY workspace_id, project_id, object_key"
            ).fetchall()
            for workspace_id, project_id, object_key, version, wrapped in rows:
                report.examined += 1
                obj_ref = f"obj:{object_key}"
                if int(version) == current_version:
                    report.already_current += 1
                    continue
                old_kek = keks.get(int(version))
                if not old_kek:
                    report.missing_version.setdefault(int(version), []).append(obj_ref)
                    continue
                try:
                    new_wrapped = rewrap_dek(wrapped, old_kek=old_kek, new_kek=current_kek)
                except CryptoError:
                    report.unopenable.append(obj_ref)
                    continue
                if not dry_run:
                    conn.execute(
                        "UPDATE object_envelopes SET key_version = %s, wrapped_dek = %s "
                        "WHERE workspace_id = %s AND project_id = %s AND object_key = %s "
                        "AND key_version = %s",
                        (
                            current_version,
                            new_wrapped,
                            workspace_id,
                            project_id,
                            object_key,
                            int(version),
                        ),
                    )
                report.rekeyed.append(RekeyedCredential(workspace_id, obj_ref, int(version)))
        return report

    def verify(
        self,
        *,
        current_kek: str,
        current_version: int,
        previous_keks: dict[int, str],
    ) -> VerifyReport:
        keks = {**previous_keks, current_version: current_kek}
        counts = self.key_versions()
        report = VerifyReport(
            current_version=current_version,
            configured_versions=sorted(keks),
            by_version=counts,
        )
        with psycopg.connect(self._dsn) as conn:
            rows = conn.execute(
                "SELECT object_key, key_version, wrapped_dek FROM object_envelopes"
            ).fetchall()
        for object_key, version, wrapped in rows:
            report.checked += 1
            obj_ref = f"obj:{object_key}"
            kek = keks.get(int(version))
            if not kek:
                report.missing_version.setdefault(int(version), []).append(obj_ref)
                continue
            try:
                unwrap_dek(wrapped, kek=kek)
                report.opened += 1
            except CryptoError:
                report.unopenable.append(obj_ref)
        return report


class InMemoryObjectEnvelopeStore:
    """In-memory envelope store matching ``PostgresObjectEnvelopeStore`` for tests."""

    def __init__(self) -> None:
        self._rows: dict[tuple[str, str, str], ObjectEnvelope] = {}

    def put(self, envelope: ObjectEnvelope) -> None:
        self._rows[(envelope.workspace_id, envelope.project_id, envelope.object_key)] = envelope

    def get(self, workspace_id: str, project_id: str, object_key: str) -> ObjectEnvelope | None:
        return self._rows.get((workspace_id, project_id, object_key))

    def delete(self, workspace_id: str, project_id: str, object_key: str) -> bool:
        return self._rows.pop((workspace_id, project_id, object_key), None) is not None

    def list_project(self, workspace_id: str, project_id: str) -> list[ObjectEnvelope]:
        return [
            env
            for (ws, prj, _), env in sorted(self._rows.items())
            if ws == workspace_id and prj == project_id
        ]

    def list_workspace_keys(self, workspace_id: str) -> list[tuple[str, str]]:
        return [(prj, key) for (ws, prj, key) in self._rows if ws == workspace_id]

    def delete_project(self, workspace_id: str, project_id: str) -> int:
        targets = [k for k in self._rows if k[0] == workspace_id and k[1] == project_id]
        for k in targets:
            del self._rows[k]
        return len(targets)

    def delete_workspace(self, workspace_id: str) -> int:
        targets = [k for k in self._rows if k[0] == workspace_id]
        for k in targets:
            del self._rows[k]
        return len(targets)

    def key_versions(self) -> list[KeyVersionCount]:
        tally: dict[int, int] = {}
        for env in self._rows.values():
            tally[env.key_version] = tally.get(env.key_version, 0) + 1
        return [KeyVersionCount(v, "active_object", tally[v]) for v in sorted(tally)]

    def rekey(
        self,
        *,
        current_kek: str,
        current_version: int,
        previous_keks: dict[int, str],
        dry_run: bool = True,
    ) -> RekeyReport:
        keks = {**previous_keks, current_version: current_kek}
        report = RekeyReport(current_version=current_version, dry_run=dry_run)
        for key, env in list(sorted(self._rows.items())):
            report.examined += 1
            obj_ref = f"obj:{env.object_key}"
            if env.key_version == current_version:
                report.already_current += 1
                continue
            old_kek = keks.get(env.key_version)
            if not old_kek:
                report.missing_version.setdefault(env.key_version, []).append(obj_ref)
                continue
            try:
                new_wrapped = rewrap_dek(env.wrapped_dek, old_kek=old_kek, new_kek=current_kek)
            except CryptoError:
                report.unopenable.append(obj_ref)
                continue
            if not dry_run:
                self._rows[key] = ObjectEnvelope(
                    workspace_id=env.workspace_id,
                    project_id=env.project_id,
                    object_key=env.object_key,
                    content_type=env.content_type,
                    key_version=current_version,
                    wrapped_dek=new_wrapped,
                    framing_version=env.framing_version,
                    chunk_size=env.chunk_size,
                    plaintext_bytes=env.plaintext_bytes,
                    plaintext_sha256=env.plaintext_sha256,
                    ciphertext_bytes=env.ciphertext_bytes,
                    ciphertext_sha256=env.ciphertext_sha256,
                    created_at=env.created_at,
                )
            report.rekeyed.append(RekeyedCredential(env.workspace_id, obj_ref, env.key_version))
        return report

    def verify(
        self,
        *,
        current_kek: str,
        current_version: int,
        previous_keks: dict[int, str],
    ) -> VerifyReport:
        keks = {**previous_keks, current_version: current_kek}
        report = VerifyReport(
            current_version=current_version,
            configured_versions=sorted(keks),
            by_version=self.key_versions(),
        )
        for env in self._rows.values():
            report.checked += 1
            obj_ref = f"obj:{env.object_key}"
            kek = keks.get(env.key_version)
            if not kek:
                report.missing_version.setdefault(env.key_version, []).append(obj_ref)
                continue
            try:
                unwrap_dek(env.wrapped_dek, kek=kek)
                report.opened += 1
            except CryptoError:
                report.unopenable.append(obj_ref)
        return report


class EncryptedR2ObjectStore:
    """``ObjectStorePort`` adapter storing client-side encrypted blobs in Cloudflare R2."""

    def __init__(
        self,
        *,
        endpoint_url: str,
        bucket: str,
        access_key_id: str,
        secret_access_key: str,
        envelopes: PostgresObjectEnvelopeStore | InMemoryObjectEnvelopeStore,
        kek: str,
        key_version: int = 1,
        previous_keks: dict[int, str] | None = None,
        region: str = "auto",
        chunk_size: int = DEFAULT_CHUNK_SIZE,
        timeout_seconds: float = 60.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._endpoint = endpoint_url.rstrip("/")
        self._bucket = bucket
        self._access_key_id = access_key_id
        self._secret_access_key = secret_access_key
        self._region = region
        self._envelopes = envelopes
        self._kek = kek
        self._key_version = key_version
        self._keks = {**(previous_keks or {}), key_version: kek}
        self._chunk_size = chunk_size
        self._timeout = timeout_seconds
        self._transport = transport

    def _remote_path(self, workspace_id: str, project_id: str, key: str) -> str:
        return (
            f"{_safe_component(workspace_id)}/{_safe_component(project_id)}/{_safe_component(key)}"
        )

    def _object_url(self, remote_path: str) -> str:
        return f"{self._endpoint}/{quote(self._bucket, safe='-_.~')}/{_canonical_uri(remote_path)}"

    def _request(
        self,
        method: str,
        url: str,
        *,
        payload: bytes = b"",
        extra_headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        headers = sign_s3_request(
            method=method,
            url=url,
            access_key_id=self._access_key_id,
            secret_access_key=self._secret_access_key,
            region=self._region,
            payload=payload,
            extra_headers=extra_headers,
        )
        with httpx.Client(
            timeout=self._timeout, follow_redirects=False, transport=self._transport
        ) as client:
            return client.request(
                method, url, content=payload if payload else None, headers=headers
            )

    def _unwrap_for(self, env: ObjectEnvelope) -> bytes:
        kek = self._keks.get(env.key_version)
        if not kek:
            raise ObjectStoreError(f"missing object storage KEK version {env.key_version}")
        try:
            return unwrap_dek(env.wrapped_dek, kek=kek)
        except CryptoError as error:
            raise ObjectStoreError("could not unwrap object encryption key") from error

    def put(
        self,
        data: bytes,
        *,
        workspace_id: str,
        project_id: str,
        content_type: str = "application/octet-stream",
        key: str | None = None,
    ) -> ObjectStat:
        key = key or str(uuid7())
        remote_path = self._remote_path(workspace_id, project_id, key)
        dek = generate_dek()
        ciphertext = encrypt_object_bytes(
            data,
            dek=dek,
            workspace_id=workspace_id,
            project_id=project_id,
            object_key=key,
            chunk_size=self._chunk_size,
        )
        wrapped = wrap_dek(dek, kek=self._kek)
        plain_hash = hashlib.sha256(data).hexdigest()
        cipher_hash = hashlib.sha256(ciphertext).hexdigest()

        url = self._object_url(remote_path)
        response = self._request(
            "PUT",
            url,
            payload=ciphertext,
            extra_headers={"content-type": "application/octet-stream"},
        )
        if response.status_code not in (200, 201, 204):
            raise ObjectStoreError(f"R2 PUT failed with HTTP {response.status_code}")

        env = ObjectEnvelope(
            workspace_id=workspace_id,
            project_id=project_id,
            object_key=key,
            content_type=content_type,
            key_version=self._key_version,
            wrapped_dek=wrapped,
            framing_version=CHUNKED_FRAMING_VERSION,
            chunk_size=self._chunk_size,
            plaintext_bytes=len(data),
            plaintext_sha256=plain_hash,
            ciphertext_bytes=len(ciphertext),
            ciphertext_sha256=cipher_hash,
            created_at=utcnow(),
        )
        self._envelopes.put(env)
        return env.to_stat()

    def register_uploaded_ciphertext(
        self,
        *,
        workspace_id: str,
        project_id: str,
        object_key: str,
        content_type: str,
        dek: bytes,
        plaintext_bytes: int,
        plaintext_sha256: str,
        ciphertext_bytes: int,
        ciphertext_sha256: str,
        chunk_size: int = DEFAULT_CHUNK_SIZE,
    ) -> ObjectStat:
        """Finalize an object uploaded directly by the GPU microservice via presigned PUT."""
        remote_path = self._remote_path(workspace_id, project_id, object_key)
        response = self._request("HEAD", self._object_url(remote_path))
        if response.status_code != 200:
            raise ObjectStoreError(f"uploaded object missing in R2 (HTTP {response.status_code})")
        remote_len = response.headers.get("content-length")
        if remote_len is not None and int(remote_len) != ciphertext_bytes:
            raise ObjectStoreError("uploaded ciphertext byte length mismatch")
        wrapped = wrap_dek(dek, kek=self._kek)
        env = ObjectEnvelope(
            workspace_id=workspace_id,
            project_id=project_id,
            object_key=object_key,
            content_type=content_type,
            key_version=self._key_version,
            wrapped_dek=wrapped,
            framing_version=CHUNKED_FRAMING_VERSION,
            chunk_size=chunk_size,
            plaintext_bytes=plaintext_bytes,
            plaintext_sha256=plaintext_sha256,
            ciphertext_bytes=ciphertext_bytes,
            ciphertext_sha256=ciphertext_sha256,
            created_at=utcnow(),
        )
        self._envelopes.put(env)
        return env.to_stat()

    def open(self, key: str, *, workspace_id: str, project_id: str) -> bytes:
        env = self._envelopes.get(workspace_id, project_id, key)
        if env is None:
            raise ObjectNotFound(f"object {key!r} not found")
        remote_path = self._remote_path(workspace_id, project_id, key)
        response = self._request("GET", self._object_url(remote_path))
        if response.status_code == 404:
            raise ObjectNotFound(f"object {key!r} not found")
        if response.status_code != 200:
            raise ObjectStoreError(f"R2 GET failed with HTTP {response.status_code}")
        ciphertext = response.content
        if hashlib.sha256(ciphertext).hexdigest() != env.ciphertext_sha256:
            raise ObjectStoreError("R2 ciphertext checksum mismatch")
        dek = self._unwrap_for(env)
        try:
            plaintext = decrypt_object_bytes(
                ciphertext,
                dek=dek,
                workspace_id=workspace_id,
                project_id=project_id,
                object_key=key,
            )
        except CryptoError as error:
            raise ObjectStoreError("encrypted object authentication failed") from error
        if hashlib.sha256(plaintext).hexdigest() != env.plaintext_sha256:
            raise ObjectStoreError("decrypted object plaintext checksum mismatch")
        return plaintext

    def stat(self, key: str, *, workspace_id: str, project_id: str) -> ObjectStat | None:
        env = self._envelopes.get(workspace_id, project_id, key)
        return env.to_stat() if env is not None else None

    def delete(self, key: str, *, workspace_id: str, project_id: str) -> bool:
        remote_path = self._remote_path(workspace_id, project_id, key)
        response = self._request("DELETE", self._object_url(remote_path))
        if response.status_code not in (200, 204, 404):
            raise ObjectStoreError(f"R2 DELETE failed with HTTP {response.status_code}")
        existed_meta = self._envelopes.delete(workspace_id, project_id, key)
        return existed_meta or response.status_code in (200, 204)

    def verify_checksum(self, key: str, *, workspace_id: str, project_id: str) -> bool:
        try:
            self.open(key, workspace_id=workspace_id, project_id=project_id)
            return True
        except (ObjectNotFound, ObjectStoreError):
            return False

    def list_objects(self, *, workspace_id: str, project_id: str) -> list[ObjectStat]:
        return [env.to_stat() for env in self._envelopes.list_project(workspace_id, project_id)]

    def _list_remote_prefix(self, prefix: str) -> list[str]:
        base = f"{self._endpoint}/{quote(self._bucket, safe='-_.~')}?list-type=2&prefix={quote(prefix, safe='-_.~/')}"
        keys: list[str] = []
        token: str | None = None
        seen_tokens: set[str] = set()
        while True:
            url = (
                f"{base}&continuation-token={quote(token, safe='')}" if token is not None else base
            )
            response = self._request("GET", url)
            if response.status_code != 200:
                logger.warning(
                    "R2 ListObjectsV2 failed with HTTP %s for prefix %r",
                    response.status_code,
                    prefix,
                )
                break
            try:
                root = ET.fromstring(response.text)
            except ET.ParseError:
                logger.warning("R2 ListObjectsV2 returned malformed XML for prefix %r", prefix)
                break
            is_truncated = False
            next_token: str | None = None
            for elem in root.iter():
                if elem.tag.endswith("Key") and elem.text:
                    keys.append(elem.text)
                elif elem.tag.endswith("IsTruncated") and elem.text:
                    is_truncated = elem.text.strip().lower() == "true"
                elif elem.tag.endswith("NextContinuationToken") and elem.text:
                    next_token = elem.text.strip()
            if not is_truncated or not next_token or next_token in seen_tokens:
                break
            seen_tokens.add(next_token)
            token = next_token
        return keys

    def delete_project(self, *, workspace_id: str, project_id: str) -> int:
        prefix = f"{_safe_component(workspace_id)}/{_safe_component(project_id)}/"
        envs = self._envelopes.list_project(workspace_id, project_id)
        remote_keys = {f"{prefix}{env.object_key}" for env in envs}
        remote_keys.update(self._list_remote_prefix(prefix))
        for remote_key in sorted(remote_keys):
            self._request("DELETE", self._object_url(remote_key))
        self._envelopes.delete_project(workspace_id, project_id)
        return len(remote_keys)

    def delete_workspace(self, *, workspace_id: str) -> int:
        prefix = f"{_safe_component(workspace_id)}/"
        remote_keys = {
            f"{prefix}{_safe_component(prj)}/{_safe_component(key)}"
            for prj, key in self._envelopes.list_workspace_keys(workspace_id)
        }
        remote_keys.update(self._list_remote_prefix(prefix))
        for remote_key in sorted(remote_keys):
            self._request("DELETE", self._object_url(remote_key))
        self._envelopes.delete_workspace(workspace_id)
        return len(remote_keys)

    def mint_get_descriptor(
        self,
        *,
        workspace_id: str,
        project_id: str,
        object_key: str,
        expires_seconds: int = 900,
    ) -> EncryptedTransferDescriptor:
        """Mint a presigned GET + unwrapped per-object DEK (never exposing the master KEK)."""
        env = self._envelopes.get(workspace_id, project_id, object_key)
        if env is None:
            raise ObjectNotFound(f"object {object_key!r} not found")
        remote_path = self._remote_path(workspace_id, project_id, object_key)
        url = presign_s3_url(
            method="GET",
            endpoint_url=self._endpoint,
            bucket=self._bucket,
            object_path=remote_path,
            access_key_id=self._access_key_id,
            secret_access_key=self._secret_access_key,
            region=self._region,
            expires_seconds=expires_seconds,
        )
        dek = self._unwrap_for(env)
        return EncryptedTransferDescriptor(
            mode="r2_presigned",
            direction="download",
            url=url,
            workspace_id=workspace_id,
            project_id=project_id,
            object_key=object_key,
            content_type=env.content_type,
            dek_b64=base64.urlsafe_b64encode(dek).decode(),
            framing_version=env.framing_version,
            chunk_size=env.chunk_size,
            expected_plaintext_sha256=env.plaintext_sha256,
            expected_ciphertext_sha256=env.ciphertext_sha256,
            expires_at=int(time.time()) + expires_seconds,
        )

    def mint_put_descriptor(
        self,
        *,
        workspace_id: str,
        project_id: str,
        content_type: str = "application/octet-stream",
        expires_seconds: int = 900,
    ) -> tuple[EncryptedTransferDescriptor, bytes]:
        """Mint a presigned PUT + fresh per-object DEK for direct GPU uploads to R2."""
        object_key = str(uuid7())
        remote_path = self._remote_path(workspace_id, project_id, object_key)
        url = presign_s3_url(
            method="PUT",
            endpoint_url=self._endpoint,
            bucket=self._bucket,
            object_path=remote_path,
            access_key_id=self._access_key_id,
            secret_access_key=self._secret_access_key,
            region=self._region,
            expires_seconds=expires_seconds,
        )
        dek = generate_dek()
        descriptor = EncryptedTransferDescriptor(
            mode="r2_presigned",
            direction="upload",
            url=url,
            workspace_id=workspace_id,
            project_id=project_id,
            object_key=object_key,
            content_type=content_type,
            dek_b64=base64.urlsafe_b64encode(dek).decode(),
            framing_version=CHUNKED_FRAMING_VERSION,
            chunk_size=self._chunk_size,
            expires_at=int(time.time()) + expires_seconds,
        )
        return descriptor, dek


@dataclass(frozen=True)
class EncryptedTransferDescriptor:
    """Scoped transfer instructions sent over TLS to ``gpu_service/`` (ADR-026)."""

    mode: Literal["r2_presigned", "core_http"]
    direction: Literal["download", "upload"]
    url: str
    workspace_id: str
    project_id: str
    object_key: str
    content_type: str
    dek_b64: str
    framing_version: int = CHUNKED_FRAMING_VERSION
    chunk_size: int = DEFAULT_CHUNK_SIZE
    expected_plaintext_sha256: str | None = None
    expected_ciphertext_sha256: str | None = None
    expires_at: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "direction": self.direction,
            "url": self.url,
            "workspace_id": self.workspace_id,
            "project_id": self.project_id,
            "object_key": self.object_key,
            "content_type": self.content_type,
            "dek_b64": self.dek_b64,
            "framing_version": self.framing_version,
            "chunk_size": self.chunk_size,
            "expected_plaintext_sha256": self.expected_plaintext_sha256,
            "expected_ciphertext_sha256": self.expected_ciphertext_sha256,
            "expires_at": self.expires_at,
        }


@dataclass
class _LocalTransferEntry:
    direction: Literal["download", "upload"]
    workspace_id: str
    project_id: str
    object_key: str
    content_type: str
    dek: bytes
    expires_at: float
    used: bool = False
    uploaded_stat: ObjectStat | None = None


class ObjectTransferService:
    """Mints encrypted transfer descriptors for both R2 and filesystem backends (ADR-026)."""

    def __init__(
        self,
        *,
        objects: Any,
        core_base_url: str = "",
        ttl_seconds: int = 900,
    ) -> None:
        self._objects = objects
        self._core_base_url = core_base_url.rstrip("/")
        self._ttl = ttl_seconds
        self._lock = threading.Lock()
        self._tokens: dict[str, _LocalTransferEntry] = {}

    @property
    def mode(self) -> Literal["r2_presigned", "core_http"]:
        return "r2_presigned" if isinstance(self._objects, EncryptedR2ObjectStore) else "core_http"

    def _sweep(self) -> None:
        now = time.time()
        expired = [tok for tok, item in self._tokens.items() if item.expires_at < now]
        for tok in expired:
            self._tokens.pop(tok, None)

    def mint_download(
        self, *, workspace_id: str, project_id: str, object_key: str
    ) -> EncryptedTransferDescriptor:
        if isinstance(self._objects, EncryptedR2ObjectStore):
            return self._objects.mint_get_descriptor(
                workspace_id=workspace_id,
                project_id=project_id,
                object_key=object_key,
                expires_seconds=self._ttl,
            )
        stat = self._objects.stat(object_key, workspace_id=workspace_id, project_id=project_id)
        if stat is None:
            raise ObjectNotFound(f"object {object_key!r} not found")
        token = secrets.token_urlsafe(32)
        dek = generate_dek()
        expires_at = time.time() + self._ttl
        with self._lock:
            self._sweep()
            self._tokens[token] = _LocalTransferEntry(
                direction="download",
                workspace_id=workspace_id,
                project_id=project_id,
                object_key=object_key,
                content_type=stat.content_type,
                dek=dek,
                expires_at=expires_at,
            )
        return EncryptedTransferDescriptor(
            mode="core_http",
            direction="download",
            url=f"{self._core_base_url}/api/v1/internal/transfers/{token}",
            workspace_id=workspace_id,
            project_id=project_id,
            object_key=object_key,
            content_type=stat.content_type,
            dek_b64=base64.urlsafe_b64encode(dek).decode(),
            expected_plaintext_sha256=stat.checksum,
            expires_at=int(expires_at),
        )

    def mint_upload(
        self,
        *,
        workspace_id: str,
        project_id: str,
        content_type: str = "application/octet-stream",
    ) -> tuple[EncryptedTransferDescriptor, bytes]:
        if isinstance(self._objects, EncryptedR2ObjectStore):
            return self._objects.mint_put_descriptor(
                workspace_id=workspace_id,
                project_id=project_id,
                content_type=content_type,
                expires_seconds=self._ttl,
            )
        token = secrets.token_urlsafe(32)
        object_key = str(uuid7())
        dek = generate_dek()
        expires_at = time.time() + self._ttl
        with self._lock:
            self._sweep()
            self._tokens[token] = _LocalTransferEntry(
                direction="upload",
                workspace_id=workspace_id,
                project_id=project_id,
                object_key=object_key,
                content_type=content_type,
                dek=dek,
                expires_at=expires_at,
            )
        descriptor = EncryptedTransferDescriptor(
            mode="core_http",
            direction="upload",
            url=f"{self._core_base_url}/api/v1/internal/transfers/{token}",
            workspace_id=workspace_id,
            project_id=project_id,
            object_key=object_key,
            content_type=content_type,
            dek_b64=base64.urlsafe_b64encode(dek).decode(),
            expires_at=int(expires_at),
        )
        return descriptor, dek

    def fulfill_download(self, token: str) -> bytes:
        with self._lock:
            self._sweep()
            entry = self._tokens.get(token)
            if entry is None or entry.direction != "download" or entry.used:
                raise ObjectNotFound("transfer token invalid or expired")
            entry.used = True
        plaintext = self._objects.open(
            entry.object_key,
            workspace_id=entry.workspace_id,
            project_id=entry.project_id,
        )
        return encrypt_object_bytes(
            plaintext,
            dek=entry.dek,
            workspace_id=entry.workspace_id,
            project_id=entry.project_id,
            object_key=entry.object_key,
        )

    def fulfill_upload(self, token: str, ciphertext: bytes) -> ObjectStat:
        with self._lock:
            self._sweep()
            entry = self._tokens.get(token)
            if entry is None or entry.direction != "upload" or entry.used:
                raise ObjectNotFound("transfer token invalid or expired")
            entry.used = True
        try:
            plaintext = decrypt_object_bytes(
                ciphertext,
                dek=entry.dek,
                workspace_id=entry.workspace_id,
                project_id=entry.project_id,
                object_key=entry.object_key,
            )
        except CryptoError as error:
            raise ObjectStoreError("uploaded object authentication failed") from error
        stat: ObjectStat = self._objects.put(
            plaintext,
            workspace_id=entry.workspace_id,
            project_id=entry.project_id,
            content_type=entry.content_type,
            key=entry.object_key,
        )
        with self._lock:
            entry.uploaded_stat = stat
        return stat
