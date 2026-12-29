"""SSRF-guarded open-data adapters (Wikipedia/Wikidata + OpenStreetMap Nominatim/Overpass) and deterministic fake (ADR-032)."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import quote, urlencode, urlsplit

import httpx

from backend.core.ssrf import (
    OutboundSizeExceededError,
    UnsafeOutboundURLError,
    safe_get_bytes,
)
from backend.domain.research import validate_research_query

logger = logging.getLogger(__name__)

POLITE_USER_AGENT = "NovelEngine/1.0 (+https://github.com/JakeGT/Novel-Engine)"
MAX_OPEN_DATA_BYTES = 512 * 1024
OPEN_DATA_ALLOWED_HOSTS = frozenset(
    {
        "nominatim.openstreetmap.org",
        "en.wikipedia.org",
        "overpass-api.de",
    }
)
_VALID_OSM_TYPES = frozenset({"node", "way", "relation"})
_HOST_MIN_INTERVAL_SECONDS: dict[str, float] = {
    "nominatim.openstreetmap.org": 1.05,
    "overpass-api.de": 0.5,
    "en.wikipedia.org": 0.1,
}
_CACHE_MAX_ENTRIES = 256
_CACHE_TTL_SECONDS = 300.0


def _valid_coord(raw_lat: Any, raw_lon: Any) -> tuple[float, float] | None:
    try:
        lat = float(raw_lat)
        lon = float(raw_lon)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(lat) and math.isfinite(lon)):
        return None
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None
    return lat, lon


def _valid_osm_ref(raw_type: Any, raw_id: Any) -> tuple[str | None, str | None]:
    osm_type = str(raw_type or "").strip().lower()
    if osm_type not in _VALID_OSM_TYPES:
        return None, None
    id_str = str(raw_id).strip() if raw_id is not None else ""
    if not id_str or not id_str.isdigit():
        return None, None
    return f"{osm_type}/{id_str}", f"https://www.openstreetmap.org/{osm_type}/{id_str}"


@dataclass(frozen=True)
class GeoPlaceResult:
    name: str
    display_name: str
    kind: str
    lat: float
    lon: float
    osm_id: str | None = None
    wikidata_id: str | None = None
    url: str = ""
    summary: str = ""


@dataclass(frozen=True)
class LandmarkResult:
    name: str
    kind: str
    lat: float
    lon: float
    osm_id: str | None = None
    wikidata_id: str | None = None
    url: str = ""
    description: str = ""


@dataclass(frozen=True)
class WikiSummaryResult:
    title: str
    extract: str
    url: str
    wikidata_id: str | None = None
    description: str = ""


class WorldOpenDataPort(Protocol):
    async def lookup_place(self, anchor: str, *, limit: int = 5) -> list[GeoPlaceResult]: ...

    async def wikipedia_summary(self, topic: str) -> WikiSummaryResult | None: ...

    async def overpass_landmarks(
        self, lat: float, lon: float, *, radius_m: int = 2500, limit: int = 12
    ) -> list[LandmarkResult]: ...

    async def aclose(self) -> None: ...


class HttpWorldOpenDataAdapter:
    """SSRF-guarded, host-allowlisted, rate-limited, cached open-data client."""

    def __init__(
        self,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        allow_http: bool = False,
        allow_private: bool = False,
        timeout: float = 12.0,
        user_agent: str = POLITE_USER_AGENT,
        rate_limit_enabled: bool | None = None,
        cache_ttl_seconds: float = _CACHE_TTL_SECONDS,
    ) -> None:
        self._transport = transport
        self._allow_http = allow_http
        self._allow_private = allow_private
        self._timeout = timeout
        self._headers = {"User-Agent": user_agent, "Accept": "application/json"}
        # Disable sleeping by default when an in-memory mock transport is injected for tests.
        self._rate_limit_enabled = (
            (transport is None) if rate_limit_enabled is None else rate_limit_enabled
        )
        self._cache_ttl = cache_ttl_seconds
        self._cache: OrderedDict[str, tuple[float, Any]] = OrderedDict()
        self._host_locks: dict[str, asyncio.Lock] = {}
        self._host_last_req: dict[str, float] = {}
        self._client: httpx.AsyncClient | None = None

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                timeout=self._timeout,
                follow_redirects=False,
                transport=self._transport,
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
            self._client = None

    def _cache_get(self, key: str) -> tuple[bool, Any]:
        now = time.monotonic()
        entry = self._cache.get(key)
        if entry is None:
            return False, None
        expires_at, value = entry
        if expires_at <= now:
            self._cache.pop(key, None)
            return False, None
        self._cache.move_to_end(key)
        return True, value

    def _cache_put(self, key: str, value: Any) -> None:
        if self._cache_ttl <= 0:
            return
        self._cache[key] = (time.monotonic() + self._cache_ttl, value)
        self._cache.move_to_end(key)
        while len(self._cache) > _CACHE_MAX_ENTRIES:
            self._cache.popitem(last=False)

    async def _throttle(self, host: str) -> None:
        if not self._rate_limit_enabled:
            return
        min_gap = _HOST_MIN_INTERVAL_SECONDS.get(host, 0.25)
        lock = self._host_locks.setdefault(host, asyncio.Lock())
        async with lock:
            last = self._host_last_req.get(host)
            now = time.monotonic()
            if last is not None and (now - last) < min_gap:
                await asyncio.sleep(min_gap - (now - last))
            self._host_last_req[host] = time.monotonic()

    async def _get_json(self, url: str) -> Any:
        hit, cached = self._cache_get(url)
        if hit:
            return cached
        host = (urlsplit(url).hostname or "").lower()
        client = self._get_client()
        last_exc: Exception | None = None
        for attempt in range(2):
            await self._throttle(host)
            try:
                _final, _ctype, body = await safe_get_bytes(
                    url,
                    max_bytes=MAX_OPEN_DATA_BYTES,
                    timeout=self._timeout,
                    total_timeout=max(self._timeout * 2.0, 20.0),
                    allow_http=self._allow_http,
                    allow_private=self._allow_private,
                    allowed_hosts=OPEN_DATA_ALLOWED_HOSTS,
                    reject_oversized=True,
                    client=client,
                    headers=self._headers,
                )
                parsed = json.loads(body.decode("utf-8", errors="replace"))
                self._cache_put(url, parsed)
                return parsed
            except httpx.HTTPStatusError as exc:
                last_exc = exc
                status = exc.response.status_code if exc.response is not None else 0
                if status in (429, 503) and attempt == 0:
                    retry_after = 0.0
                    if self._rate_limit_enabled and exc.response is not None:
                        raw_ra = exc.response.headers.get("retry-after", "")
                        try:
                            retry_after = min(3.0, max(0.2, float(raw_ra)))
                        except ValueError:
                            retry_after = 1.0
                    if retry_after > 0:
                        await asyncio.sleep(retry_after)
                    continue
                logger.warning("world_open_data: HTTP %s from %s", status, host)
                return None
            except (UnsafeOutboundURLError, OutboundSizeExceededError) as exc:
                logger.warning("world_open_data: blocked response from %s: %s", host, exc)
                return None
            except (httpx.HTTPError, TimeoutError, ValueError) as exc:
                last_exc = exc
                if attempt == 0 and isinstance(exc, (httpx.TransportError, TimeoutError)):
                    if self._rate_limit_enabled:
                        await asyncio.sleep(0.5)
                    continue
                logger.warning(
                    "world_open_data: request to %s failed (%s)", host, type(exc).__name__
                )
                return None
        if last_exc is not None:
            logger.warning("world_open_data: exhausted retries for %s", host)
        return None

    async def lookup_place(self, anchor: str, *, limit: int = 5) -> list[GeoPlaceResult]:
        clean = validate_research_query(anchor)
        params = urlencode(
            {
                "q": clean,
                "format": "jsonv2",
                "limit": max(1, min(limit, 8)),
                "extratags": 1,
                "namedetails": 1,
            }
        )
        data = await self._get_json(f"https://nominatim.openstreetmap.org/search?{params}")
        if not isinstance(data, list):
            return []
        results: list[GeoPlaceResult] = []
        for item in data[:limit]:
            if not isinstance(item, dict):
                continue
            coords = _valid_coord(item.get("lat"), item.get("lon"))
            if coords is None:
                continue
            lat, lon = coords
            osm_id, osm_url = _valid_osm_ref(item.get("osm_type"), item.get("osm_id"))
            raw_extra = item.get("extratags")
            extra: dict[str, Any] = raw_extra if isinstance(raw_extra, dict) else {}
            wikidata = str(extra.get("wikidata") or "").strip() or None
            name = str(item.get("name") or item.get("display_name") or clean).split(",")[0].strip()
            results.append(
                GeoPlaceResult(
                    name=name,
                    display_name=str(item.get("display_name") or name),
                    kind=str(item.get("type") or item.get("category") or "place"),
                    lat=lat,
                    lon=lon,
                    osm_id=osm_id,
                    wikidata_id=wikidata,
                    url=osm_url or "https://www.openstreetmap.org/",
                    summary=str(item.get("display_name") or ""),
                )
            )
        return results

    async def wikipedia_summary(self, topic: str) -> WikiSummaryResult | None:
        clean = validate_research_query(topic)
        primary = clean.split(",")[0].strip()
        if not primary:
            return None
        slug = quote(primary.replace(" ", "_"), safe="")
        if not slug:
            return None
        data = await self._get_json(f"https://en.wikipedia.org/api/rest_v1/page/summary/{slug}")
        if not isinstance(data, dict) or not data.get("extract"):
            return None
        if str(data.get("type") or "").lower() == "disambiguation":
            return None
        content_urls = data.get("content_urls") or {}
        desktop = content_urls.get("desktop") if isinstance(content_urls, dict) else {}
        page_url = (
            str(desktop.get("page") or "")
            if isinstance(desktop, dict)
            else f"https://en.wikipedia.org/wiki/{slug}"
        )
        return WikiSummaryResult(
            title=str(data.get("title") or primary),
            extract=str(data.get("extract") or "")[:2400],
            url=page_url or f"https://en.wikipedia.org/wiki/{slug}",
            wikidata_id=str(data.get("wikibase_item") or "").strip() or None,
            description=str(data.get("description") or ""),
        )

    async def overpass_landmarks(
        self, lat: float, lon: float, *, radius_m: int = 2500, limit: int = 12
    ) -> list[LandmarkResult]:
        coords = _valid_coord(lat, lon)
        if coords is None:
            return []
        vlat, vlon = coords
        r = max(300, min(radius_m, 8000))
        ql = (
            f"[out:json][timeout:10];"
            f"("
            f'nwr["place"~"suburb|quarter|neighbourhood"]["name"](around:{r},{vlat:.5f},{vlon:.5f});'
            f'nwr["waterway"~"river|canal"]["name"](around:{r},{vlat:.5f},{vlon:.5f});'
            f'nwr["historic"]["name"](around:{r},{vlat:.5f},{vlon:.5f});'
            f'nwr["tourism"~"attraction|museum"]["name"](around:{r},{vlat:.5f},{vlon:.5f});'
            f");out center {max(5, min(limit * 2, 40))};"
        )
        url = f"https://overpass-api.de/api/interpreter?{urlencode({'data': ql})}"
        data = await self._get_json(url)
        if not isinstance(data, dict):
            return []
        elements = data.get("elements")
        if not isinstance(elements, list):
            return []
        seen: set[str] = set()
        results: list[LandmarkResult] = []
        for el in elements:
            if not isinstance(el, dict):
                continue
            raw_tags = el.get("tags")
            tags: dict[str, Any] = raw_tags if isinstance(raw_tags, dict) else {}
            name = str(tags.get("name") or "").strip()
            if not name or name.lower() in seen:
                continue
            raw_center = el.get("center")
            center: dict[str, Any] = raw_center if isinstance(raw_center, dict) else el
            el_coords = _valid_coord(center.get("lat"), center.get("lon"))
            if el_coords is None:
                continue
            elat, elon = el_coords
            seen.add(name.lower())
            kind = str(
                tags.get("place")
                or tags.get("waterway")
                or tags.get("historic")
                or tags.get("tourism")
                or "landmark"
            )
            osm_id, osm_url = _valid_osm_ref(el.get("type"), el.get("id"))
            results.append(
                LandmarkResult(
                    name=name,
                    kind=kind,
                    lat=elat,
                    lon=elon,
                    osm_id=osm_id,
                    wikidata_id=str(tags.get("wikidata") or "").strip() or None,
                    url=osm_url or "https://www.openstreetmap.org/",
                    description=str(tags.get("description") or ""),
                )
            )
            if len(results) >= limit:
                break
        return results


# ------------------------------------------------------------------ deterministic fake


class FakeWorldOpenDataAdapter:
    """Hermetic deterministic open-data adapter with Exeter, Bristol, and generic fixtures."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    async def aclose(self) -> None:
        return None

    async def lookup_place(self, anchor: str, *, limit: int = 5) -> list[GeoPlaceResult]:
        clean = validate_research_query(anchor)
        self.calls.append(("lookup_place", clean))
        low = clean.lower()
        if "exeter" in low:
            return [
                GeoPlaceResult(
                    name="Exeter",
                    display_name="Exeter, Devon, South West England, United Kingdom",
                    kind="city",
                    lat=50.7236,
                    lon=-3.5275,
                    osm_id="relation/167505",
                    wikidata_id="Q134672",
                    url="https://www.openstreetmap.org/relation/167505",
                    summary="Historic cathedral city on the River Exe in Devon.",
                )
            ][:limit]
        if "bristol" in low:
            return [
                GeoPlaceResult(
                    name="Bristol",
                    display_name="Bristol, South West England, United Kingdom",
                    kind="city",
                    lat=51.4545,
                    lon=-2.5879,
                    osm_id="relation/57582",
                    wikidata_id="Q23154",
                    url="https://www.openstreetmap.org/relation/57582",
                    summary="Maritime city built along the tidal River Avon and Floating Harbour.",
                )
            ][:limit]
        primary = clean.split(",")[0].strip() or "Harborford"
        return [
            GeoPlaceResult(
                name=primary,
                display_name=f"{clean} (Gazetteer Match)",
                kind="city",
                lat=51.1,
                lon=-2.9,
                osm_id="node/990001",
                wikidata_id="Q990001",
                url="https://www.openstreetmap.org/node/990001",
                summary=f"Regional center around {primary}.",
            )
        ][:limit]

    async def wikipedia_summary(self, topic: str) -> WikiSummaryResult | None:
        clean = validate_research_query(topic)
        self.calls.append(("wikipedia_summary", clean))
        low = clean.lower()
        if "exeter" in low:
            return WikiSummaryResult(
                title="Exeter",
                extract=(
                    "Exeter is a historic cathedral city on the River Exe in Devon. Founded as the "
                    "Roman fortress of Isca Dumnoniorum, it grew around a walled red-sandstone core, "
                    "the medieval Cathedral Close, the Guildhall on High Street, Rougemont Castle "
                    "above the northern walls, and the wool-trade Custom House on Exeter Quay linked "
                    "to the sea by the sixteenth-century Exeter Ship Canal."
                ),
                url="https://en.wikipedia.org/wiki/Exeter",
                wikidata_id="Q134672",
                description="Cathedral city in Devon, England",
            )
        if "bristol" in low:
            return WikiSummaryResult(
                title="Bristol",
                extract=(
                    "Bristol is a port city straddling the River Avon in South West England. Its "
                    "impounded Floating Harbour transformed tidal mudflats into deep-water quays "
                    "dominated by the Society of Merchant Venturers, overlooked by steep red-brick "
                    "and limestone terraces in Clifton and medieval timber lanes around St Nicholas Market."
                ),
                url="https://en.wikipedia.org/wiki/Bristol",
                wikidata_id="Q23154",
                description="City in South West England",
            )
        primary = clean.split(",")[0].strip() or "Harborford"
        return WikiSummaryResult(
            title=primary,
            extract=(
                f"{primary} is a historic market and river settlement shaped by bridge tolls, "
                f"guild halls, and surrounding ridge neighborhoods."
            ),
            url=f"https://en.wikipedia.org/wiki/{quote(primary.replace(' ', '_'))}",
            wikidata_id="Q990001",
            description=f"Overview of {primary}",
        )

    async def overpass_landmarks(
        self, lat: float, lon: float, *, radius_m: int = 2500, limit: int = 12
    ) -> list[LandmarkResult]:
        del radius_m
        self.calls.append(("overpass_landmarks", f"{lat:.4f},{lon:.4f}"))
        if abs(lat - 50.7236) < 0.15 and abs(lon - (-3.5275)) < 0.15:
            items = [
                LandmarkResult(
                    name="Cathedral Close",
                    kind="quarter",
                    lat=50.7225,
                    lon=-3.5299,
                    osm_id="way/10101",
                    wikidata_id="Q1131400",
                    url="https://www.openstreetmap.org/way/10101",
                    description="Walled green surrounding the gothic cathedral and medieval timber houses.",
                ),
                LandmarkResult(
                    name="Exeter Quay",
                    kind="harbor",
                    lat=50.7181,
                    lon=-3.5326,
                    osm_id="way/10102",
                    wikidata_id="Q5420123",
                    url="https://www.openstreetmap.org/way/10102",
                    description="Stone wharves, cellars carved into red sandstone cliffs, and the brick Custom House.",
                ),
                LandmarkResult(
                    name="Rougemont Castle",
                    kind="castle",
                    lat=50.7263,
                    lon=-3.5295,
                    osm_id="way/10103",
                    wikidata_id="Q1566039",
                    url="https://www.openstreetmap.org/way/10103",
                    description="Red-volcanic-stone Norman gatehouse commanding the northern ridge.",
                ),
                LandmarkResult(
                    name="St Thomas",
                    kind="suburb",
                    lat=50.7176,
                    lon=-3.5418,
                    osm_id="node/10104",
                    wikidata_id="Q7595550",
                    url="https://www.openstreetmap.org/node/10104",
                    description="Low-lying working district across Exe Bridge, prone to river fog and flooding.",
                ),
                LandmarkResult(
                    name="Southernhay",
                    kind="quarter",
                    lat=50.7229,
                    lon=-3.5245,
                    osm_id="way/10105",
                    url="https://www.openstreetmap.org/way/10105",
                    description="Georgian brick terraces of solicitors, physicians, and quiet elm-shaded lawns.",
                ),
                LandmarkResult(
                    name="River Exe",
                    kind="river",
                    lat=50.7192,
                    lon=-3.5364,
                    osm_id="way/10106",
                    wikidata_id="Q19715",
                    url="https://www.openstreetmap.org/way/10106",
                    description="Fast-running river splitting past leats and millraces below the western wall.",
                ),
            ]
            return items[:limit]
        if abs(lat - 51.4545) < 0.15 and abs(lon - (-2.5879)) < 0.15:
            items = [
                LandmarkResult(
                    name="Floating Harbour",
                    kind="harbor",
                    lat=51.4488,
                    lon=-2.6012,
                    osm_id="way/20201",
                    wikidata_id="Q3073812",
                    url="https://www.openstreetmap.org/way/20201",
                    description="Impounded docks ringed by bonded warehouses, cranes, and transit sheds.",
                ),
                LandmarkResult(
                    name="Clifton",
                    kind="suburb",
                    lat=51.4569,
                    lon=-2.6184,
                    osm_id="node/20202",
                    wikidata_id="Q1101342",
                    url="https://www.openstreetmap.org/node/20202",
                    description="Hilltop Georgian crescents overlooking the Avon Gorge.",
                ),
                LandmarkResult(
                    name="Redcliffe",
                    kind="quarter",
                    lat=51.4465,
                    lon=-2.5882,
                    osm_id="node/20203",
                    wikidata_id="Q7305635",
                    url="https://www.openstreetmap.org/node/20203",
                    description="Sandstone caves, glassworks, and merchant parish south of the harbour.",
                ),
                LandmarkResult(
                    name="St Nicholas Market",
                    kind="attraction",
                    lat=51.4541,
                    lon=-2.5937,
                    osm_id="way/20204",
                    wikidata_id="Q7594933",
                    url="https://www.openstreetmap.org/way/20204",
                    description="Covered Georgian exchange and brass merchant nails at the old crossroads.",
                ),
            ]
            return items[:limit]
        return [
            LandmarkResult(
                name="Old Market Square",
                kind="quarter",
                lat=lat + 0.002,
                lon=lon + 0.001,
                osm_id="node/990101",
                url="https://www.openstreetmap.org/node/990101",
                description="Central paved square surrounded by stone civic buildings.",
            ),
            LandmarkResult(
                name="Lower Quayside",
                kind="harbor",
                lat=lat - 0.004,
                lon=lon - 0.005,
                osm_id="node/990102",
                url="https://www.openstreetmap.org/node/990102",
                description="Warehouses and timber wharves along the lower bend.",
            ),
            LandmarkResult(
                name="North Ridge",
                kind="suburb",
                lat=lat + 0.006,
                lon=lon - 0.003,
                osm_id="node/990103",
                url="https://www.openstreetmap.org/node/990103",
                description="Elevated terrace looking across the rooftops and river mist.",
            ),
        ][:limit]


__all__ = [
    "FakeWorldOpenDataAdapter",
    "GeoPlaceResult",
    "HttpWorldOpenDataAdapter",
    "LandmarkResult",
    "POLITE_USER_AGENT",
    "WikiSummaryResult",
    "WorldOpenDataPort",
]
