"""Outbound URL validation and SSRF-hardened redirect following (ADR-027, ADR-028).

Shared by web research fetching (Slice 1D) and workspace BYO GPU endpoint registration
(Slice 2A). Blocks credentials, metadata endpoints, loopback/RFC1918/link-local/CGNAT/
multicast/reserved/unspecified addresses, and IPv4-mapped IPv6 equivalents.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Callable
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
    max_redirects: int = MAX_REDIRECT_HOPS,
    allow_http: bool = False,
    allow_private: bool = False,
    resolver: Callable[[str, int], list[str]] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[str, str, bytes]:
    """GET a URL with manual per-hop SSRF validation and a strict byte cap.

    Returns ``(final_url, content_type, body_bytes)``.
    """
    current = await asyncio.to_thread(
        validate_outbound_url,
        url,
        allow_http=allow_http,
        allow_private=allow_private,
        resolver=resolver,
    )
    async with httpx.AsyncClient(
        timeout=timeout,
        follow_redirects=False,
        transport=transport,
    ) as client:
        for _hop in range(max_redirects + 1):
            async with client.stream("GET", current, headers=headers) as response:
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
                        resolver=resolver,
                    )
                    continue
                response.raise_for_status()
                content_type = response.headers.get("content-type", "")
                chunks: list[bytes] = []
                total = 0
                async for chunk in response.aiter_bytes():
                    total += len(chunk)
                    if total > max_bytes:
                        chunks.append(chunk[: max_bytes - (total - len(chunk))])
                        break
                    chunks.append(chunk)
                return current, content_type, b"".join(chunks)
    raise UnsafeOutboundURLError("Too many redirects.")


__all__ = [
    "DEFAULT_MAX_BYTES",
    "MAX_REDIRECT_HOPS",
    "UnsafeOutboundURLError",
    "safe_get_bytes",
    "validate_outbound_url",
]
