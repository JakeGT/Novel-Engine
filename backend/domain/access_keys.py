"""Access keys for other assistants (QRY-003, ADR-024, ADR-033).

A member creates a personal access key so an assistant they already use can connect
to one story (or every story of theirs in one workspace) through the MCP endpoint.
The key is shown once; only its SHA-256 digest is stored, so it can never be shown
again. Under ADR-033 keys carry explicit additive permission scopes, defaulting to
``read_only`` while keeping ``may_suggest`` as a derived compatibility field.

Format (after GitHub's and GitLab's token formats): a fixed prefix that secret
scanners can match, 43 random base62 characters (256 bits), and a 6-character
base62 CRC32 of the random part, so a mistyped or made-up key is refused before
anything is looked up. The checksum is not a security control; the digest is.
"""

from __future__ import annotations

import secrets
import zlib
from collections.abc import Sequence
from datetime import datetime, timedelta
from enum import StrEnum

from pydantic import BaseModel, Field, model_validator

from backend.domain.identity import utcnow

KEY_PREFIX = "nvlpat_"
_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
_RANDOM_LENGTH = 43  # 62**43 > 2**256
_CHECKSUM_LENGTH = 6  # 62**6 > 2**32
KEY_LENGTH = len(KEY_PREFIX) + _RANDOM_LENGTH + _CHECKSUM_LENGTH

DEFAULT_LIFETIME_DAYS = 90
MAX_LIFETIME_DAYS = 365
COMMIT_CANON_MAX_LIFETIME_DAYS = 30
ELEVATED_SCOPE_MAX_LIFETIME_DAYS = 180
# Enough for every assistant a person uses; a bound so a script cannot mint thousands.
MAX_ACTIVE_KEYS_PER_MEMBER = 20
# Calls one key may make in a minute, through the shared rate limiter.
DEFAULT_CALLS_PER_MINUTE = 120
# Malformed or unknown keys from one address in a minute before it is told to wait.
FAILED_ATTEMPTS_PER_MINUTE = 30


class AccessKeyScope(StrEnum):
    """Explicit additive MCP permission scopes (ADR-033)."""

    READ_ONLY = "read_only"
    SUGGEST_CANON = "suggest_canon"
    STUDIO_WRITE = "studio_write"
    RESEARCH_AND_JOBS = "research_and_jobs"
    MANAGE_PROJECTS = "manage_projects"
    COMMIT_CANON = "commit_canon"


CANONICAL_SCOPE_ORDER: tuple[AccessKeyScope, ...] = (
    AccessKeyScope.READ_ONLY,
    AccessKeyScope.SUGGEST_CANON,
    AccessKeyScope.STUDIO_WRITE,
    AccessKeyScope.RESEARCH_AND_JOBS,
    AccessKeyScope.MANAGE_PROJECTS,
    AccessKeyScope.COMMIT_CANON,
)

SCOPE_MAX_DAYS: dict[AccessKeyScope, int] = {
    AccessKeyScope.READ_ONLY: MAX_LIFETIME_DAYS,
    AccessKeyScope.SUGGEST_CANON: MAX_LIFETIME_DAYS,
    AccessKeyScope.STUDIO_WRITE: MAX_LIFETIME_DAYS,
    AccessKeyScope.RESEARCH_AND_JOBS: ELEVATED_SCOPE_MAX_LIFETIME_DAYS,
    AccessKeyScope.MANAGE_PROJECTS: ELEVATED_SCOPE_MAX_LIFETIME_DAYS,
    AccessKeyScope.COMMIT_CANON: COMMIT_CANON_MAX_LIFETIME_DAYS,
}


def normalize_scopes(
    scopes: Sequence[AccessKeyScope | str] | None = None,
    *,
    may_suggest: bool = False,
) -> tuple[AccessKeyScope, ...]:
    """Return canonical ordered scopes, always including ``read_only``.

    When ``scopes`` is omitted (``None``), derives scopes from legacy ``may_suggest``.
    """
    chosen: set[AccessKeyScope] = {AccessKeyScope.READ_ONLY}
    if scopes is None:
        if may_suggest:
            chosen.add(AccessKeyScope.SUGGEST_CANON)
    else:
        for raw in scopes:
            chosen.add(raw if isinstance(raw, AccessKeyScope) else AccessKeyScope(str(raw)))
        if may_suggest:
            chosen.add(AccessKeyScope.SUGGEST_CANON)
    return tuple(s for s in CANONICAL_SCOPE_ORDER if s in chosen)


def max_lifetime_for_scopes(scopes: Sequence[AccessKeyScope]) -> int:
    """Return the strictest maximum TTL (in days) across all granted scopes."""
    normalized = normalize_scopes(scopes)
    return min(SCOPE_MAX_DAYS[scope] for scope in normalized)


class RevokedBecause(StrEnum):
    """Why a key stopped working: said in plain words wherever it is shown."""

    HOLDER = "holder"  # the person who made it withdrew it
    OWNER = "owner"  # a workspace owner withdrew it
    ACCESS_LOST = "access_lost"  # its holder no longer has access to what it reads
    ACCOUNT_CLOSED = "account_closed"  # its holder's account is no longer active


class AccessKeyStatus(StrEnum):
    ACTIVE = "active"
    EXPIRED = "expired"
    REVOKED = "revoked"


class AccessKey(BaseModel):
    """A stored key. ``token_hash`` is the SHA-256 digest; the key itself is never kept."""

    id: str
    workspace_id: str
    user_id: str
    # None: every story its holder can read in the workspace.
    project_id: str | None = None
    name: str
    # The key's last four characters, so its holder can tell keys apart.
    hint: str
    may_suggest: bool = False
    scopes: tuple[AccessKeyScope, ...] = (AccessKeyScope.READ_ONLY,)
    token_hash: str
    created_at: datetime = Field(default_factory=utcnow)
    expires_at: datetime
    last_used_at: datetime | None = None
    revoked_at: datetime | None = None
    revoked_reason: RevokedBecause | None = None

    @model_validator(mode="after")
    def _sync_scopes(self) -> AccessKey:
        normalized = normalize_scopes(self.scopes, may_suggest=self.may_suggest)
        self.scopes = normalized
        self.may_suggest = AccessKeyScope.SUGGEST_CANON in normalized
        return self

    def has_scope(self, scope: AccessKeyScope) -> bool:
        return scope in self.scopes

    def status(self, now: datetime | None = None) -> AccessKeyStatus:
        if self.revoked_at is not None:
            return AccessKeyStatus.REVOKED
        if self.expires_at <= (now or utcnow()):
            return AccessKeyStatus.EXPIRED
        return AccessKeyStatus.ACTIVE


class AccessKeyUse(BaseModel):
    """How often a key called one tool on one day. Counts only: never what was read."""

    day: str
    tool: str
    calls: int
    refused: int = 0


def _base62(number: int, width: int) -> str:
    digits: list[str] = []
    while number:
        number, digit = divmod(number, 62)
        digits.append(_ALPHABET[digit])
    return "".join(reversed(digits)).rjust(width, "0")


def _checksum(random_part: str) -> str:
    return _base62(zlib.crc32(random_part.encode("ascii")), _CHECKSUM_LENGTH)


def generate_key() -> str:
    """A new key: prefix, 256 random bits in base62, and a CRC32 checksum."""
    random_part = _base62(secrets.randbits(256), _RANDOM_LENGTH)
    return f"{KEY_PREFIX}{random_part}{_checksum(random_part)}"


def well_formed(key: str) -> bool:
    """Whether a presented key has the right shape and checksum (no lookup)."""
    if len(key) != KEY_LENGTH or not key.startswith(KEY_PREFIX):
        return False
    body = key[len(KEY_PREFIX) :]
    if any(character not in _ALPHABET for character in body):
        return False
    random_part, checksum = body[:_RANDOM_LENGTH], body[_RANDOM_LENGTH:]
    return secrets.compare_digest(_checksum(random_part), checksum)


def key_hint(key: str) -> str:
    return key[-4:]


def lifetime(days: int | None, *, max_days: int = MAX_LIFETIME_DAYS) -> timedelta:
    """The lifetime asked for, within scope-derived bounds."""
    cap = max(1, min(max_days, MAX_LIFETIME_DAYS))
    chosen = min(DEFAULT_LIFETIME_DAYS, cap) if days is None else days
    if chosen < 1 or chosen > cap:
        raise ValueError(f"A key with these permissions lasts between 1 and {cap} days.")
    return timedelta(days=chosen)


__all__ = [
    "CANONICAL_SCOPE_ORDER",
    "COMMIT_CANON_MAX_LIFETIME_DAYS",
    "DEFAULT_CALLS_PER_MINUTE",
    "DEFAULT_LIFETIME_DAYS",
    "ELEVATED_SCOPE_MAX_LIFETIME_DAYS",
    "FAILED_ATTEMPTS_PER_MINUTE",
    "KEY_LENGTH",
    "KEY_PREFIX",
    "MAX_ACTIVE_KEYS_PER_MEMBER",
    "MAX_LIFETIME_DAYS",
    "SCOPE_MAX_DAYS",
    "AccessKey",
    "AccessKeyScope",
    "AccessKeyStatus",
    "AccessKeyUse",
    "RevokedBecause",
    "generate_key",
    "key_hint",
    "lifetime",
    "max_lifetime_for_scopes",
    "normalize_scopes",
    "well_formed",
]
