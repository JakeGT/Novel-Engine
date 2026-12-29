"""Outbound URL validation and SSRF-hardened redirect following (ADR-027, ADR-028, ADR-032).

Shared by web research fetching (Slice 1D), workspace BYO GPU endpoint registration
(Slice 2A), and real-world open-data adapters (Wave 3D). Blocks credentials, metadata
endpoints, loopback/RFC1918/link-local/CGNAT/multicast/reserved/unspecified addresses,
and IPv4-mapped IPv6 equivalents, with optional host allowlists and bounded wall-clock /
decompression-safe reads.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import socket
from collections.abc import Callable, Collection
from urllib.parse import urljoin, urlparse

import httpx

MAX_REDIRECT_HOPS = 3
DEFAULT_MAX_BYTES = 512 * 1024  # 512 KiB

_METADATA_HOSTS = frozenset(
    {
        "metadata.google.internal",
        "metadata.goog",
        "metadata.internal",
        "instance-data",
    }
)


class UnsafeOutboundURLError(ValueError):
    """Raised when an outbound URL violates SSRF protections."""


class OutboundSizeExceededError(UnsafeOutboundURLError):
    """Raised when a remote response exceeds the allowed byte ceiling."""


def _is_blocked_ip(raw: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(raw, ipaddress.IPv6Address) and raw.ipv4_mapped is not None:
        return _is_blocked_ip(raw.ipv4_mapped)
    cgnat = ipaddress.ip_network("100.64.0.0/10")
    if isinstance(raw, ipaddress.IPv4Address) and raw in cgnat:
        return True
    return bool(
        raw.is_private
        or raw.is_loopback
        or raw.is_link_local
        or raw.is_multicast
        or raw.is_reserved
        or raw.is_unspecified
    )


def _default_resolver(host: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos if info[4]]


def validate_outbound_url(
    url: str,
    *,
    allow_http: bool = False,
    allow_private: bool = False,
    allowed_hosts: Collection[str] | None = None,
    resolver: Callable[[str, int], list[str]] | None = None,
) -> str:
    """Validate ``url`` for outbound fetches. Returns the cleaned URL or raises."""
    cleaned = (url or "").strip()
    parsed = urlparse(cleaned)
    scheme = parsed.scheme.lower()
    if scheme not in ("https", "http"):
        raise UnsafeOutboundURLError("Only https:// links are allowed.")
    if scheme == "http" and not allow_http:
        raise UnsafeOutboundURLError("Only https:// links are allowed.")
    if parsed.username or parsed.password:
        raise UnsafeOutboundURLError("Links with embedded credentials are not allowed.")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise UnsafeOutboundURLError("Link is missing a host name.")
    if allowed_hosts is not None:
        normalized = {h.strip().lower().rstrip(".") for h in allowed_hosts}
        if host not in normalized:
            raise UnsafeOutboundURLError("Host is not in the allowed outbound host list.")
    if host in _METADATA_HOSTS or host.endswith(".internal"):
        raise UnsafeOutboundURLError("Internal or metadata addresses are not allowed.")
    if not allow_private:
        if host in ("localhost", "localhost.localdomain") or host.endswith(".localhost"):
            raise UnsafeOutboundURLError("Local addresses are not allowed.")
        # Direct IP literal check before DNS lookup.
        try:
            literal = ipaddress.ip_address(host)
        except ValueError:
            literal = None
        if literal is not None:
            if _is_blocked_ip(literal):
                raise UnsafeOutboundURLError("Private or reserved IP addresses are not allowed.")
        else:
            port = parsed.port or (443 if scheme == "https" else 80)
            lookup = resolver or _default_resolver
            try:
                addresses = lookup(host, port)
            except OSError as error:
                raise UnsafeOutboundURLError("Could not resolve host address.") from error
            if not addresses:
                raise UnsafeOutboundURLError("Host resolved to no addresses.")
            for addr in addresses:
                try:
                    ip = ipaddress.ip_address(addr.split("%", 1)[0])
                except ValueError as error:
                    raise UnsafeOutboundURLError("Host resolved to an invalid address.") from error
                if _is_blocked_ip(ip):
                    raise UnsafeOutboundURLError("Host resolves to a blocked network address.")
    return cleaned


async def safe_get_bytes(
    url: str,
    *,
    max_bytes: int = DEFAULT_MAX_BYTES,
    timeout: float = 12.0,
    total_timeout: float | None = None,
    max_redirects: int = MAX_REDIRECT_HOPS,
    allow_http: bool = False,
    allow_private: bool = False,
    allowed_hosts: Collection[str] | None = None,
    reject_oversized: bool = False,
    resolver: Callable[[str, int], list[str]] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    client: httpx.AsyncClient | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[str, str, bytes]:
    """GET a URL with per-hop SSRF + host-allowlist validation, total wall-clock timeout,
    and a strict byte cap (requesting ``Accept-Encoding: identity`` by default so a gzip/br
    decompression bomb cannot expand past ``max_bytes`` in memory).

    Returns ``(final_url, content_type, body_bytes)``.
    """
    current = await asyncio.to_thread(
        validate_outbound_url,
        url,
        allow_http=allow_http,
        allow_private=allow_private,
        allowed_hosts=allowed_hosts,
        resolver=resolver,
    )
    req_headers = dict(headers or {})
    if not any(k.lower() == "accept-encoding" for k in req_headers):
        req_headers["Accept-Encoding"] = "identity"

    deadline = total_timeout if total_timeout is not None else max(timeout * 2.0, 20.0)

    @contextlib.asynccontextmanager
    async def _use_client():
        if client is not None:
            yield client
        else:
            async with httpx.AsyncClient(
                timeout=timeout,
                follow_redirects=False,
                transport=transport,
            ) as owned:
                yield owned

    async with asyncio.timeout(deadline):
        async with _use_client() as active_client:
            for _hop in range(max_redirects + 1):
                async with active_client.stream(
                    "GET", current, headers=req_headers, timeout=timeout
                ) as response:
                    if response.status_code in (301, 302, 303, 307, 308):
                        location = response.headers.get("location")
                        if not location:
                            raise UnsafeOutboundURLError("Redirect response missing location.")
                        nxt = urljoin(current, location)
                        current = await asyncio.to_thread(
                            validate_outbound_url,
                            nxt,
                            allow_http=allow_http,
                            allow_private=allow_private,
                            allowed_hosts=allowed_hosts,
                            resolver=resolver,
                        )
                        continue
                    response.raise_for_status()
                    declared = response.headers.get("content-length", "")
                    if reject_oversized and declared.isdigit() and int(declared) > max_bytes:
                        raise OutboundSizeExceededError("Remote response exceeds maximum size.")
                    content_type = response.headers.get("content-type", "")
                    chunks: list[bytes] = []
                    total = 0
                    async for chunk in response.aiter_bytes():
                        total += len(chunk)
                        if total > max_bytes:
                            if reject_oversized:
                                raise OutboundSizeExceededError(
                                    "Remote response exceeds maximum size."
                                )
                            chunks.append(chunk[: max_bytes - (total - len(chunk))])
                            break
                        chunks.append(chunk)
                    return current, content_type, b"".join(chunks)
    raise UnsafeOutboundURLError("Too many redirects.")


__all__ = [
    "DEFAULT_MAX_BYTES",
    "MAX_REDIRECT_HOPS",
    "OutboundSizeExceededError",
    "UnsafeOutboundURLError",
    "safe_get_bytes",
    "validate_outbound_url",
]
