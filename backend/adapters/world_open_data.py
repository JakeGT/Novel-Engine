"""SSRF-guarded open-data adapters (Wikipedia/Wikidata + OpenStreetMap Nominatim/Overpass) and deterministic fake (ADR-032)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import quote, urlencode

import httpx

from backend.core.ssrf import UnsafeOutboundURLError, safe_get_bytes
from backend.domain.research import validate_research_query

POLITE_USER_AGENT = "NovelEngine/1.0 (+https://github.com/JakeGT/Novel-Engine)"
MAX_OPEN_DATA_BYTES = 512 * 1024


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
    sections: tuple[str, ...] = field(default_factory=tuple)


class WorldOpenDataPort(Protocol):
    async def lookup_place(self, anchor: str, *, limit: int = 5) -> list[GeoPlaceResult]: ...

    async def wikipedia_summary(self, topic: str) -> WikiSummaryResult | None: ...

    async def overpass_landmarks(
        self, lat: float, lon: float, *, radius_m: int = 2500, limit: int = 12
    ) -> list[LandmarkResult]: ...


class HttpWorldOpenDataAdapter:
    """SSRF-guarded, byte-capped, polite-UA open-data client for Nominatim, Wikipedia, and Overpass."""

    def __init__(
        self,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        allow_http: bool = False,
        allow_private: bool = False,
        timeout: float = 12.0,
        user_agent: str = POLITE_USER_AGENT,
    ) -> None:
        self._transport = transport
        self._allow_http = allow_http
        self._allow_private = allow_private
        self._timeout = timeout
        self._headers = {"User-Agent": user_agent, "Accept": "application/json"}

    async def _get_json(self, url: str) -> Any:
        try:
            _final, _ctype, body = await safe_get_bytes(
                url,
                max_bytes=MAX_OPEN_DATA_BYTES,
                timeout=self._timeout,
                allow_http=self._allow_http,
                allow_private=self._allow_private,
                transport=self._transport,
                headers=self._headers,
            )
            return json.loads(body.decode("utf-8", errors="replace"))
        except (UnsafeOutboundURLError, httpx.HTTPError, ValueError):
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
            try:
                lat = float(item["lat"])
                lon = float(item["lon"])
            except (KeyError, TypeError, ValueError):
                continue
            osm_type = str(item.get("osm_type") or "node")
            osm_raw_id = item.get("osm_id")
            osm_id = f"{osm_type}/{osm_raw_id}" if osm_raw_id is not None else None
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
                    url=(
                        f"https://www.openstreetmap.org/{osm_type}/{osm_raw_id}"
                        if osm_raw_id is not None
                        else "https://www.openstreetmap.org/"
                    ),
                    summary=str(item.get("display_name") or ""),
                )
            )
        return results

    async def wikipedia_summary(self, topic: str) -> WikiSummaryResult | None:
        clean = validate_research_query(topic)
        primary = clean.split(",")[0].strip()
        slug = quote(primary.replace(" ", "_"), safe="")
        data = await self._get_json(f"https://en.wikipedia.org/api/rest_v1/page/summary/{slug}")
        if not isinstance(data, dict) or not data.get("extract"):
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
        r = max(300, min(radius_m, 8000))
        ql = (
            f"[out:json][timeout:10];"
            f"("
            f'node["place"~"suburb|quarter|neighbourhood"](around:{r},{lat:.5f},{lon:.5f});'
            f'way["waterway"~"river|canal"](around:{r},{lat:.5f},{lon:.5f});'
            f'node["historic"](around:{r},{lat:.5f},{lon:.5f});'
            f'node["tourism"~"attraction|museum"](around:{r},{lat:.5f},{lon:.5f});'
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
            try:
                elat = float(center["lat"])
                elon = float(center["lon"])
            except (KeyError, TypeError, ValueError):
                continue
            seen.add(name.lower())
            kind = str(
                tags.get("place")
                or tags.get("waterway")
                or tags.get("historic")
                or tags.get("tourism")
                or "landmark"
            )
            etype = str(el.get("type") or "node")
            eid = el.get("id")
            osm_id = f"{etype}/{eid}" if eid is not None else None
            results.append(
                LandmarkResult(
                    name=name,
                    kind=kind,
                    lat=elat,
                    lon=elon,
                    osm_id=osm_id,
                    wikidata_id=str(tags.get("wikidata") or "").strip() or None,
                    url=(
                        f"https://www.openstreetmap.org/{etype}/{eid}"
                        if eid is not None
                        else "https://www.openstreetmap.org/"
                    ),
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
                sections=("History", "Geography", "Exeter Quay", "Cathedral Close"),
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
                sections=("History", "Floating Harbour", "Clifton", "Redcliffe"),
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
