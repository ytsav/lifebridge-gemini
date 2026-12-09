"""Live environmental telemetry, bounded OSM emergency facility finder, 48h news, USGS seismic & SOS deduplication."""
from __future__ import annotations

import asyncio
import datetime
import email.utils
import logging
import math
import re
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Any, Optional

import httpx

from .models import ExternalProof, ExtractedClaim, NearbyFacility, VerificationAlert
from .security import BoundedTTLCache

logger = logging.getLogger("lifebridge.crisis_verifier")

HTTP_HEADERS = {"User-Agent": "LifeBridge-Hackathon-Verifier/1.0 (https://github.com)"}

# Bounded TTL caches: 15 min for geocoding, 5 min for live news
_geocode_cache: BoundedTTLCache[dict[str, Any]] = BoundedTTLCache(maxsize=128, ttl_seconds=900.0)
_news_cache: BoundedTTLCache[list[dict[str, str]]] = BoundedTTLCache(maxsize=64, ttl_seconds=300.0)

_RE_COUNTRY_CODE = re.compile(r"[a-zA-Z]{2}")
_RE_NON_DIGITS = re.compile(r"\D")

NON_EMERGENCY_KEYWORDS = (
    "dental", "eye", "netralaya", "vision", "skin", "derma", "cosmetic",
    "fertility", "ivf", "oncology", "cancer", "hcg", "maternity", "women",
    "ayurveda", "homeopath", "physio", "diagnostic", "pathology", "scan",
    "clinic", "nursing home", "ent ",
)


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return round(2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a)), 2)


async def fetch_live_environment(
    client: httpx.AsyncClient,
    city: Optional[str] = None,
    lat: Optional[float] = None,
    lon: Optional[float] = None,
    facility_type: str = "hospital",
    include_weather: bool = True,
    urgent_emergency: bool = False,
) -> dict[str, Any]:
    """Live geolocation (OSM Nominatim), weather & AQI (Open-Meteo), and bounded nearby facilities."""
    resolved_name = city or "Selected Coordinates"
    country_code: Optional[str] = None
    osm_url = None

    if (lat is None or lon is None) and city:
        geo_key = city.strip().lower()
        cached_geo = _geocode_cache.get(geo_key)
        if cached_geo:
            lat = cached_geo["lat"]
            lon = cached_geo["lon"]
            resolved_name = cached_geo["resolved_name"]
            country_code = cached_geo["country_code"]
            osm_url = cached_geo["osm_url"]
        else:
            try:
                r = await client.get(
                    "https://nominatim.openstreetmap.org/search",
                    params={"q": city, "format": "json", "limit": 1, "addressdetails": 1},
                    headers=HTTP_HEADERS,
                    timeout=6.0,
                )
                if r.status_code == 200 and r.json():
                    hit = r.json()[0]
                    lat = float(hit["lat"])
                    lon = float(hit["lon"])
                    resolved_name = hit.get("display_name", city)
                    cc = (hit.get("address") or {}).get("country_code")
                    if cc and _RE_COUNTRY_CODE.fullmatch(str(cc)):
                        country_code = str(cc).upper()
                    osm_url = f"https://www.openstreetmap.org/?mlat={lat}&mlon={lon}#map=14/{lat}/{lon}"
                    _geocode_cache.set(
                        geo_key,
                        {
                            "lat": lat,
                            "lon": lon,
                            "resolved_name": resolved_name,
                            "country_code": country_code,
                            "osm_url": osm_url,
                        },
                    )
            except (httpx.HTTPError, ValueError, KeyError) as exc:
                logger.debug("Nominatim geocode failed for '%s': %s", city, exc)

    if lat is None or lon is None:
        return {"found": False, "error": "Could not geocode location"}

    if not osm_url:
        osm_url = f"https://www.openstreetmap.org/?mlat={lat}&mlon={lon}#map=14/{lat}/{lon}"

    async def _get_weather() -> dict[str, Any]:
        try:
            wr = await client.get(
                "https://api.open-meteo.com/v1/forecast",
                params={
                    "latitude": lat,
                    "longitude": lon,
                    "current": "temperature_2m,relative_humidity_2m,precipitation,rain,weather_code,wind_speed_10m",
                    "forecast_days": 1,
                },
                timeout=4.0,
            )
            if wr.status_code == 200:
                curr = wr.json().get("current", {})
                return {
                    "temperature_c": curr.get("temperature_2m"),
                    "humidity_pct": curr.get("relative_humidity_2m"),
                    "rain_mm": curr.get("rain"),
                    "precipitation_mm": curr.get("precipitation"),
                    "wind_kmh": curr.get("wind_speed_10m"),
                    "weather_code": curr.get("weather_code"),
                    "time": curr.get("time"),
                    "source_url": f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}&current=temperature_2m,rain,wind_speed_10m",
                }
        except (httpx.HTTPError, ValueError) as exc:
            logger.debug("Open-Meteo weather failed: %s", exc)
        return {}

    async def _get_aqi() -> dict[str, Any]:
        try:
            ar = await client.get(
                "https://air-quality-api.open-meteo.com/v1/air-quality",
                params={"latitude": lat, "longitude": lon, "current": "pm2_5,pm10,us_aqi"},
                timeout=4.0,
            )
            if ar.status_code == 200:
                acurr = ar.json().get("current", {})
                return {
                    "us_aqi": acurr.get("us_aqi"),
                    "pm2_5": acurr.get("pm2_5"),
                    "pm10": acurr.get("pm10"),
                    "time": acurr.get("time"),
                    "source_url": f"https://open-meteo.com/en/docs/air-quality-api#latitude={lat}&longitude={lon}",
                }
        except (httpx.HTTPError, ValueError) as exc:
            logger.debug("Open-Meteo AQI failed: %s", exc)
        return {}

    async def _get_hospitals() -> list[NearbyFacility]:
        found: list[NearbyFacility] = []
        base_term = facility_type.strip() or "hospital"
        if urgent_emergency and base_term.lower() in {"hospital", "clinic"}:
            search_terms = ["emergency hospital", "multispecialty hospital", "hospital"]
        else:
            search_terms = [base_term]
            if base_term.lower() != "hospital":
                search_terms.append("hospital")

        delta = 0.16
        viewbox = f"{lon - delta:.4f},{lat + delta:.4f},{lon + delta:.4f},{lat - delta:.4f}"

        for term in search_terms:
            try:
                nr = await client.get(
                    "https://nominatim.openstreetmap.org/search",
                    params={
                        "q": term,
                        "format": "json",
                        "limit": 10,
                        "viewbox": viewbox,
                        "bounded": 1,
                        "extratags": 1,
                    },
                    headers=HTTP_HEADERS,
                    timeout=4.5,
                )
                if nr.status_code == 200:
                    seen: set[str] = set()
                    scored: list[tuple[int, float, NearbyFacility]] = []
                    for hit in nr.json():
                        name = (hit.get("display_name") or "").split(",")[0].strip()
                        if not name or name.lower() in seen:
                            continue
                        osm_type = str(hit.get("type") or "").lower()
                        extra = hit.get("extratags") or {}
                        has_er_tag = str(extra.get("emergency") or "").lower() == "yes"
                        if urgent_emergency and base_term.lower() in {"hospital", "clinic"}:
                            if osm_type in {"dentist", "pharmacy", "veterinary", "optician", "clinic", "doctors"} and not has_er_tag:
                                continue
                            if not has_er_tag and any(bad in name.lower() for bad in NON_EMERGENCY_KEYWORDS):
                                continue
                        seen.add(name.lower())
                        elat, elon = float(hit["lat"]), float(hit["lon"])
                        dist = _haversine_km(lat, lon, elat, elon)
                        if dist > 25.0:
                            continue
                        priority_rank = 0 if has_er_tag else (1 if osm_type == "hospital" else 2)
                        scored.append(
                            (
                                priority_rank,
                                dist,
                                NearbyFacility(
                                    name=name,
                                    kind="Emergency Hospital" if (has_er_tag or (urgent_emergency and "hospital" in term)) else term.title(),
                                    distance_km=dist,
                                    lat=elat,
                                    lon=elon,
                                    maps_url=f"https://www.google.com/maps/dir/?api=1&destination={elat},{elon}&travelmode=driving",
                                ),
                            )
                        )
                    scored.sort(key=lambda item: (item[0], item[1]))
                    found.extend(item[2] for item in scored)
                    if len(found) >= 3:
                        break
            except (httpx.HTTPError, ValueError, KeyError) as exc:
                logger.debug("OSM facility search failed for '%s': %s", term, exc)
                continue
        found.sort(key=lambda f: f.distance_km if f.distance_km is not None else 999)
        return found[:5]

    if include_weather:
        weather, aqi, facilities = await asyncio.gather(_get_weather(), _get_aqi(), _get_hospitals())
    else:
        weather, aqi = {}, {}
        facilities = await _get_hospitals()

    return {
        "found": True,
        "location_name": resolved_name,
        "country_code": country_code,
        "lat": lat,
        "lon": lon,
        "osm_url": osm_url,
        "traffic_url": f"https://www.google.com/maps/@{lat},{lon},13z/data=!5m1!1e1",
        "weather": weather,
        "aqi": aqi,
        "facilities": [f.model_dump() for f in facilities],
    }


async def fetch_live_news_headlines(
    client: httpx.AsyncClient,
    query: str,
    limit: int = 4,
    country_code: Optional[str] = None,
) -> list[dict[str, str]]:
    """Fetch ONLY recent breaking news headlines (strictly <= 48 hours old) via Google News RSS."""
    if not query or len(query.strip()) < 3:
        return []
    cache_key = f"{query.strip().lower()[:80]}|{country_code or ''}"
    cached = _news_cache.get(cache_key)
    if cached is not None:
        return cached[:limit]

    encoded = urllib.parse.quote_plus(f"{query.strip()[:80]} when:2d")
    if country_code and _RE_COUNTRY_CODE.fullmatch(country_code):
        cc = country_code.upper()
        url = f"https://news.google.com/rss/search?q={encoded}&hl=en-{cc}&gl={cc}&ceid={cc}:en"
    else:
        url = f"https://news.google.com/rss/search?q={encoded}&hl=en"

    cutoff = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=48)
    try:
        r = await client.get(url, headers=HTTP_HEADERS, timeout=5.0)
        if r.status_code != 200:
            return []
        xml_text = r.text or ""
        if len(xml_text) > 512_000 or "<!doctype" in xml_text.lower() or "<!entity" in xml_text.lower():
            return []
        root = ET.fromstring(xml_text)
        items: list[dict[str, str]] = []
        for item in root.findall(".//item"):
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            pub = (item.findtext("pubDate") or "").strip()
            if not (title and link and pub):
                continue
            if not (link.startswith("https://") or link.startswith("http://")):
                continue
            try:
                pub_dt = email.utils.parsedate_to_datetime(pub)
                if pub_dt.tzinfo is None:
                    pub_dt = pub_dt.replace(tzinfo=datetime.timezone.utc)
                if pub_dt < cutoff:
                    continue
            except (TypeError, ValueError):
                continue
            items.append({"title": title, "url": link, "published": pub})
            if len(items) >= limit:
                break
        if items:
            _news_cache.set(cache_key, items)
        return items
    except (httpx.HTTPError, ET.ParseError) as exc:
        logger.debug("Google News RSS failed for '%s': %s", query, exc)
        return []


async def check_live_earthquakes(
    client: httpx.AsyncClient, lat: float, lon: float
) -> list[dict[str, Any]]:
    """Verify earthquake/tremor claims live against USGS global seismic API (350 km radius)."""
    try:
        r = await client.get(
            "https://earthquake.usgs.gov/fdsnws/event/1/query",
            params={
                "format": "geojson",
                "latitude": lat,
                "longitude": lon,
                "maxradiuskm": 350,
                "minmagnitude": 2.5,
                "limit": 3,
            },
            timeout=5.0,
        )
        if r.status_code == 200:
            feats = r.json().get("features") or []
            return [
                {
                    "magnitude": f.get("properties", {}).get("mag"),
                    "place": f.get("properties", {}).get("place"),
                    "url": (
                        f.get("properties", {}).get("url")
                        if str(f.get("properties", {}).get("url") or "").startswith(("https://", "http://"))
                        else None
                    ),
                }
                for f in feats
            ]
    except (httpx.HTTPError, ValueError) as exc:
        logger.debug("USGS earthquake check failed: %s", exc)
    return []


def run_crisis_verification_engine(
    claims: list[ExtractedClaim],
    live_env: Optional[dict[str, Any]],
) -> list[VerificationAlert]:
    """Deterministic crisis verification: phone deduplication and live weather/AQI corroboration."""
    alerts: list[VerificationAlert] = []

    phone_map: dict[str, list[ExtractedClaim]] = {}
    for c in claims:
        if c.category == "contact":
            digits = _RE_NON_DIGITS.sub("", c.value or "")
            if len(digits) >= 10:
                phone_map.setdefault(digits[-10:], []).append(c)

    for phone, group in phone_map.items():
        if len(group) >= 2:
            src_ids = sorted({c.source_id for c in group})
            if len(src_ids) >= 2:
                alerts.append(
                    VerificationAlert(
                        id=f"ALERT_DUP_PHONE_{phone[-4:]}",
                        severity="warning",
                        title=f"Duplicate SOS Reports Merged (Phone ending {phone[-4:]})",
                        explanation=f"The same contact number appears across multiple inputs ({', '.join(src_ids)}). Merged into one ticket to avoid duplicate dispatch and draining the caller's battery.",
                        claim_ids=[c.id for c in group],
                        source_ids=src_ids,
                        proofs=[
                            ExternalProof(
                                authority="Duplicate Report Check",
                                title="Same phone number in multiple messages",
                                snippet=f"Phone number ending in {phone[-4:]} appeared in more than one message, so we combined them.",
                                status="warning",
                            )
                        ],
                        rule_id="DET_CRISIS_DUPLICATE_PHONE",
                    )
                )

    if live_env and live_env.get("found"):
        w = live_env.get("weather") or {}
        aqi = live_env.get("aqi") or {}
        rain = w.get("rain_mm")
        temp = w.get("temperature_c")
        us_aqi = aqi.get("us_aqi")

        for c in claims:
            if c.category in {"weather_claim", "hazard"}:
                txt = f"{c.label} {c.value} {c.source_quote}".lower()
                if any(k in txt for k in ("rain", "flood", "storm", "cyclone", "waterlog")) and rain is not None:
                    proof = ExternalProof(
                        authority="Open-Meteo Live Weather",
                        title=f"Live Telemetry at {live_env.get('location_name', 'Location')[:40]}",
                        snippet=f"Current live rainfall: {rain} mm, Wind: {w.get('wind_kmh')} km/h, Temp: {temp}°C.",
                        url=w.get("source_url"),
                        status="verified" if rain > 0 else "warning",
                    )
                    c.external_proofs.append(proof)
                    if rain == 0:
                        alerts.append(
                            VerificationAlert(
                                id=f"ALERT_WEATHER_MISMATCH_{c.id}",
                                severity="warning",
                                title="Live Sensor Check: 0 mm Current Rainfall Reported",
                                explanation=f"{c.source_id} mentions flooding/rain, while live Open-Meteo telemetry currently reads 0.0 mm active rain (standing water may remain from earlier rain, or forward may be outdated — verify timestamp before dispatch).",
                                claim_ids=[c.id],
                                source_ids=[c.source_id],
                                proofs=[proof],
                                rule_id="DET_LIVE_WEATHER_CROSSCHECK",
                            )
                        )
                    else:
                        c.verification_status = "verified"

        if us_aqi is not None and us_aqi >= 200:
            alerts.append(
                VerificationAlert(
                    id="ALERT_LIVE_AQI_HIGH",
                    severity="critical" if us_aqi >= 300 else "warning",
                    title=f"Live Hazardous Air Quality Verified (US AQI {us_aqi})",
                    explanation=f"Live Open-Meteo sensor reads US AQI {us_aqi} (PM2.5: {aqi.get('pm2_5')} ug/m3). Limit outdoor exposure for elderly, children, and respiratory patients.",
                    claim_ids=[],
                    source_ids=[],
                    proofs=[
                        ExternalProof(
                            authority="Open-Meteo Live Air Quality",
                            title="Live PM2.5 / US AQI Reading",
                            snippet=f"US AQI: {us_aqi}, PM2.5: {aqi.get('pm2_5')} ug/m3, PM10: {aqi.get('pm10')} ug/m3.",
                            url=aqi.get("source_url"),
                            status="conflict" if us_aqi >= 300 else "warning",
                        )
                    ],
                    rule_id="DET_LIVE_AQI_THRESHOLD",
                )
            )
        if temp is not None and temp >= 40.0:
            alerts.append(
                VerificationAlert(
                    id="ALERT_LIVE_HEATWAVE",
                    severity="critical",
                    title=f"Live Extreme Heat Verified ({temp}°C)",
                    explanation=f"Live Open-Meteo temperature at location is {temp}°C. High heatstroke risk for outdoor workers and elderly residents.",
                    claim_ids=[],
                    source_ids=[],
                    proofs=[
                        ExternalProof(
                            authority="Open-Meteo Live Weather",
                            title="Live Temperature Telemetry",
                            snippet=f"Temperature: {temp}°C, Humidity: {w.get('humidity_pct')}%.",
                            url=w.get("source_url"),
                            status="conflict",
                        )
                    ],
                    rule_id="DET_LIVE_HEAT_THRESHOLD",
                )
            )

    return alerts
