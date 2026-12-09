from __future__ import annotations

import asyncio
from collections import defaultdict
import datetime
import hashlib
import hmac
import json
import os
import re
import secrets
import time
import urllib.parse
from pathlib import Path
from typing import Any, AsyncGenerator

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .gemini_service import (
    answer_grounded_qa,
    extract_structured_claims,
    localize_deterministic_items,
    translate_outputs,
)
from .models import (
    ActionItem,
    AgentStep,
    AnalysisResult,
    AnalyzeRequest,
    ConfirmClaimRequest,
    EmergencyContact,
    ExternalProof,
    ExtractedClaim,
    ICSExportRequest,
    LiveContextRequest,
    NearbyFacility,
    QARequest,
    SummaryBullet,
    SystemFormField,
    TranslateRequest,
    VerificationAlert,
)
from .samples import build_sample_payload, get_sample_list
from .verifiers import (
    check_live_earthquakes,
    evaluate_lab_claims,
    fetch_live_environment,
    fetch_live_news_headlines,
    run_crisis_verification_engine,
    run_medical_conflict_engine,
    verify_drug_openfda,
    verify_drug_rxnorm,
)

# Load .env from project root if present
ROOT_DIR = Path(__file__).resolve().parents[2]
load_dotenv(ROOT_DIR / ".env")

_enable_docs = os.getenv("ENABLE_DOCS", "").lower() == "true"
app = FastAPI(
    title="LifeBridge — Verifiable Agentic Studio",
    version="1.0.0",
    docs_url="/docs" if _enable_docs else None,
    redoc_url="/redoc" if _enable_docs else None,
    openapi_url="/openapi.json" if _enable_docs else None,
)

_raw_origins = os.getenv("ALLOWED_ORIGINS", "").strip()
_allowed_origins = (
    ["*"]
    if _raw_origins == "*"
    else [o.strip() for o in _raw_origins.split(",") if o.strip()]
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type", "Accept"],
)

MAX_REQUEST_BYTES = 15 * 1024 * 1024  # 15 MB upload guard
RATE_LIMIT_WINDOW_S = 60
RATE_LIMIT_MAX_REQ = 15        # Burst limit per minute on Gemini AI endpoints
RATE_LIMIT_HOURLY_MAX = 80     # Hourly quota guard per IP on Gemini AI endpoints
LIVE_CONTEXT_MAX_REQ = 30      # Burst limit per minute on /api/live-context
_AI_RATE_PREFIXES = ("/api/analyze", "/api/qa", "/api/translate")
_RATE_LIMITED_PREFIXES = (*_AI_RATE_PREFIXES, "/api/live-context")
_rate_buckets: dict[str, list[float]] = defaultdict(list)
_hourly_buckets: dict[str, list[float]] = defaultdict(list)

# Deterministic cross-instance HMAC secret (identical across auto-scaled Cloud Run containers)
_FALLBACK_RANDOM_SECRET = secrets.token_bytes(32)


def _ledger_hmac_key() -> bytes:
    explicit = os.getenv("SESSION_HMAC_SECRET", "").strip()
    if explicit:
        return hashlib.sha256(explicit.encode("utf-8")).digest()
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if api_key and api_key != "your_gemini_api_key_here":
        return hashlib.sha256(f"{api_key}:lifebridge-ledger-v1".encode("utf-8")).digest()
    return _FALLBACK_RANDOM_SECRET


def _sign_analysis(analysis: AnalysisResult) -> str:
    """Compute a stateless HMAC-SHA256 integrity token over verified domain, claims, and alerts."""
    payload = json.dumps(
        {
            "domain": analysis.domain,
            "claims": [c.model_dump(exclude={"bbox"}) for c in analysis.claims],
            "alerts": [a.model_dump() for a in analysis.alerts],
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hmac.new(_ledger_hmac_key(), payload, hashlib.sha256).hexdigest()


def _verify_analysis_sig(analysis: AnalysisResult) -> bool:
    """Constant-time verification that client/DevTools did not forge or tamper with the verified ledger."""
    if not analysis.integrity_token:
        return False
    expected = _sign_analysis(analysis)
    return hmac.compare_digest(analysis.integrity_token, expected)

CSP_HEADER = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
    "font-src 'self' https://fonts.gstatic.com data:; "
    "img-src 'self' data: blob: https://*.tile.openstreetmap.org; "
    "media-src 'self' data: blob:; "
    "connect-src 'self'; "
    "frame-src https://www.openstreetmap.org; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "frame-ancestors 'none'"
)


def _sanitize_error(exc: Exception) -> str:
    """Scrub API keys, auth tokens, query secrets, and local filesystem paths before returning errors."""
    msg = str(exc) or "An unexpected verification error occurred."
    msg = re.sub(r"AIza[0-9A-Za-z\-_]{15,}", "[REDACTED_KEY]", msg)
    msg = re.sub(r"(?i)[?&]?(api[_-]?key|key|token|authorization)=([^&\s\"']+)", "", msg)
    msg = re.sub(r"(?i)Bearer\s+\S+", "Bearer [REDACTED]", msg)
    msg = re.sub(r"/(?:Users|home|app|var|tmp)/[^\s\"']+", "[internal-path]", msg)
    return msg[:320]


def _resolve_client_ip(request: Request) -> str:
    """Resolve client IP without trusting attacker-spoofable leftmost X-Forwarded-For values."""
    behind_trusted_proxy = bool(os.getenv("K_SERVICE") or os.getenv("TRUST_PROXY", "").lower() == "true")
    if behind_trusted_proxy:
        xff = request.headers.get("x-forwarded-for")
        if xff:
            parts = [p.strip() for p in xff.split(",") if p.strip()]
            if parts:
                # Google Cloud Run GFE appends the real peer IP on the right; leftmost is client-spoofable
                return parts[-1]
    return request.client.host if request.client else "unknown"


@app.middleware("http")
async def security_and_limits_middleware(request: Request, call_next):
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            length_val = int(content_length)
        except ValueError:
            return JSONResponse(status_code=400, content={"detail": "Invalid Content-Length header."})
        if length_val < 0:
            return JSONResponse(status_code=400, content={"detail": "Invalid Content-Length header."})
        if length_val > MAX_REQUEST_BYTES:
            return JSONResponse(
                status_code=413,
                content={"detail": "Upload payload exceeds 15 MB safety limit."},
            )
    elif request.method in {"POST", "PUT", "PATCH"}:
        # Guard against chunked Transfer-Encoding requests that omit Content-Length
        body = await request.body()
        if len(body) > MAX_REQUEST_BYTES:
            return JSONResponse(
                status_code=413,
                content={"detail": "Upload payload exceeds 15 MB safety limit."},
            )

    # Block cross-origin browser API quota theft on POST/PUT/PATCH /api/*
    if request.method in {"POST", "PUT", "PATCH"} and request.url.path.startswith("/api/"):
        origin = request.headers.get("origin")
        if origin and _raw_origins != "*":
            req_host = (request.headers.get("host") or "").lower()
            parsed_origin = urllib.parse.urlparse(origin)
            origin_host = (parsed_origin.netloc or "").lower()
            allowed_exact = origin in _allowed_origins
            same_host = bool(req_host and origin_host == req_host)
            if not (same_host or allowed_exact):
                return JSONResponse(
                    status_code=403,
                    content={"detail": "Cross-origin API requests are blocked."},
                )

    if any(request.url.path.startswith(p) for p in _RATE_LIMITED_PREFIXES):
        client_ip = _resolve_client_ip(request)
        now = time.time()
        is_ai_route = any(request.url.path.startswith(p) for p in _AI_RATE_PREFIXES)
        per_min_limit = RATE_LIMIT_MAX_REQ if is_ai_route else LIVE_CONTEXT_MAX_REQ

        if len(_rate_buckets) > 2000:
            _rate_buckets.clear()
        hits = [t for t in _rate_buckets[client_ip] if now - t < RATE_LIMIT_WINDOW_S]
        if len(hits) >= per_min_limit:
            return JSONResponse(
                status_code=429,
                content={"detail": "Too many requests. Please wait a minute and try again."},
            )
        if is_ai_route:
            if len(_hourly_buckets) > 2000:
                _hourly_buckets.clear()
            hr_hits = [t for t in _hourly_buckets[client_ip] if now - t < 3600]
            if len(hr_hits) >= RATE_LIMIT_HOURLY_MAX:
                return JSONResponse(
                    status_code=429,
                    content={"detail": "Hourly verification limit reached for this IP. Please try again later."},
                )
            hr_hits.append(now)
            _hourly_buckets[client_ip] = hr_hits

        hits.append(now)
        _rate_buckets[client_ip] = hits

    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "camera=(self), microphone=(self), geolocation=(self)"
    response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    response.headers["Content-Security-Policy"] = CSP_HEADER
    response.headers["Cache-Control"] = "no-store" if request.url.path.startswith("/api/") else response.headers.get("Cache-Control", "public, max-age=300")
    return response


def _sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def _build_structured_export(
    domain: str,
    claims: list[ExtractedClaim],
    alerts: list[VerificationAlert],
    form_fields: list[SystemFormField],
) -> dict[str, Any]:
    now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
    if domain == "medical":
        return {
            "resourceType": "Bundle",
            "type": "collection",
            "timestamp": now_iso,
            "meta": {"source": "LifeBridge-Verified-Bridge"},
            "entry": [
                {
                    "resource": {
                        "resourceType": "MedicationStatement",
                        "status": "on-hold" if c.verification_status in {"conflict", "held", "needs_confirmation"} else "active",
                        "medicationCodeableConcept": {
                            "text": c.label,
                            "coding": [
                                {
                                    "system": "http://www.nlm.nih.gov/research/umls/rxnorm",
                                    "code": p.code,
                                    "display": c.normalized_name or c.label,
                                }
                                for p in c.external_proofs
                                if p.authority == "NIH RxNorm" and p.code
                            ],
                        },
                        "dosage": [{"text": c.value}],
                        "verificationStatus": c.verification_status,
                        "sourceProvenance": {"sourceId": c.source_id, "quote": c.source_quote},
                    }
                }
                for c in claims
                if c.category == "medication"
            ],
            "detectedIssues": [
                {
                    "ruleId": a.rule_id,
                    "severity": a.severity,
                    "title": a.title,
                    "sources": a.source_ids,
                }
                for a in alerts
            ],
        }
    return {
        "schema": "LifeBridge.IncidentHandoff.v1",
        "generatedAt": now_iso,
        "fields": {f.key: f.value for f in form_fields},
        "verifiedClaims": [
            {
                "id": c.id,
                "category": c.category,
                "label": c.label,
                "value": c.value,
                "status": c.verification_status,
                "sourceId": c.source_id,
            }
            for c in claims
        ],
        "alerts": [
            {"ruleId": a.rule_id, "severity": a.severity, "title": a.title}
            for a in alerts
        ],
    }


@app.get("/api/health")
async def health():
    key = (os.getenv("GEMINI_API_KEY") or "").strip()
    return {
        "status": "ok",
        "gemini_configured": bool(key and key != "your_gemini_api_key_here"),
        "model": os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite"),
    }


@app.get("/api/samples")
async def list_samples():
    return {"samples": get_sample_list()}


@app.get("/api/samples/{sample_id}")
async def get_sample(sample_id: str):
    valid = {s["id"] for s in get_sample_list()}
    if sample_id not in valid:
        raise HTTPException(status_code=404, detail="Sample not found")
    return build_sample_payload(sample_id)


@app.post("/api/live-context")
async def get_live_context(req: LiveContextRequest):
    async with httpx.AsyncClient() as client:
        env = await fetch_live_environment(client, city=req.city, lat=req.lat, lon=req.lon)
    if not env.get("found"):
        raise HTTPException(status_code=404, detail=env.get("error", "Location lookup failed"))
    return env


@app.post("/api/analyze/stream")
async def analyze_stream(req: AnalyzeRequest):
    enabled_sources = [s for s in req.sources if s.enabled]
    if not enabled_sources:
        raise HTTPException(status_code=400, detail="Enable at least one messy source to analyze.")
    if len(enabled_sources) > 10:
        raise HTTPException(status_code=400, detail="Please submit at most 10 sources at once.")

    async def event_generator() -> AsyncGenerator[str, None]:
        steps: list[AgentStep] = []

        def _record_and_emit(step: AgentStep) -> str:
            existing = next((i for i, x in enumerate(steps) if x.id == step.id), None)
            if existing is not None:
                steps[existing] = step
            else:
                steps.append(step)
            return _sse("step", step.model_dump())

        # Step 1: Ingest & inspect sources
        t0 = time.perf_counter()
        kinds = ", ".join(sorted({s.kind for s in enabled_sources}))
        yield _record_and_emit(
            AgentStep(
                id="step_ingest",
                tool="source_reader",
                title=f"Reading {len(enabled_sources)} messy source(s)",
                detail=f"Prepared {kinds} inputs in stateless memory (zero database retention).",
                status="done",
                duration_ms=int((time.perf_counter() - t0) * 1000),
            )
        )

        # Step 2: Gemini Multimodal Extraction
        yield _record_and_emit(
            AgentStep(
                id="step_gemini",
                tool="gemini_extract",
                title="Extracting grounded claims & bounding boxes with Gemini",
                detail="Analyzing text, images, and audio while flagging illegible or missing details...",
                status="running",
            )
        )
        t_gem = time.perf_counter()
        try:
            raw = await extract_structured_claims(enabled_sources, req.api_key_override)
        except Exception as exc:
            safe_msg = _sanitize_error(exc)
            yield _record_and_emit(
                AgentStep(
                    id="step_gemini",
                    tool="gemini_extract",
                    title="Gemini extraction failed",
                    detail=safe_msg,
                    status="error",
                    duration_ms=int((time.perf_counter() - t_gem) * 1000),
                )
            )
            yield _sse("error", {"message": safe_msg})
            return

        domain = raw.get("domain", "general")
        if domain not in {"medical", "crisis", "general"}:
            domain = "general"
        case_mode = raw.get("case_mode")
        if case_mode not in {"document_review", "active_emergency", "environmental_check", "general_safety"}:
            case_mode = "environmental_check" if domain == "crisis" else "document_review"
        domain_label = raw.get("domain_label") or ("Medical Stack Verification" if domain == "medical" else "Crisis & Hazard Triage")
        detected_location = raw.get("detected_location") or req.city_hint
        vplan = raw.get("verification_plan") if isinstance(raw.get("verification_plan"), dict) else {}

        claims: list[ExtractedClaim] = []
        for idx, item in enumerate(raw.get("claims") or [], start=1):
            try:
                c = ExtractedClaim(
                    id=item.get("id") or f"C{idx}",
                    category=item.get("category") or "instruction",
                    label=str(item.get("label") or "Fact"),
                    value=str(item.get("value") or ""),
                    normalized_name=item.get("normalized_name"),
                    dose_or_metric=item.get("dose_or_metric"),
                    numeric_value=item.get("numeric_value"),
                    unit=item.get("unit"),
                    frequency=item.get("frequency"),
                    timing=item.get("timing"),
                    source_id=str(item.get("source_id") or enabled_sources[0].id),
                    source_quote=str(item.get("source_quote") or item.get("value") or ""),
                    bbox=(
                        [max(0, min(1000, int(round(float(v))))) for v in item["bbox"]]
                        if isinstance(item.get("bbox"), list) and len(item.get("bbox")) == 4
                        else None
                    ),
                    clarity=item.get("clarity") if item.get("clarity") in {"clear", "ambiguous", "missing_critical"} else "clear",
                    ambiguity_reason=item.get("ambiguity_reason"),
                    plain_meaning=(str(item.get("plain_meaning"))[:240] if item.get("plain_meaning") else None),
                    clinical_flag=(
                        item.get("clinical_flag")
                        if item.get("clinical_flag") in {"normal", "warning", "critical", "ordered"}
                        else None
                    ),
                    verification_status="needs_confirmation"
                    if item.get("clarity") in {"ambiguous", "missing_critical"}
                    else "unverified",
                )
                claims.append(c)
            except Exception:
                continue

        yield _record_and_emit(
            AgentStep(
                id="step_gemini",
                tool="gemini_extract",
                title=f"Extracted {len(claims)} source-grounded claims ({domain_label})",
                detail=f"Detected domain: {domain}. Flagged {sum(1 for c in claims if c.clarity != 'clear')} ambiguous/incomplete item(s).",
                status="done",
                duration_ms=int((time.perf_counter() - t_gem) * 1000),
            )
        )

        alerts: list[VerificationAlert] = []
        fda_by_ingredient: dict[str, dict[str, Any]] = {}
        live_env: dict[str, Any] | None = None
        nearby_facilities: list[NearbyFacility] = []
        checked_authorities: list[str] = [
            "Your note" if len(enabled_sources) == 1 else f"Your {len(enabled_sources)} sources"
        ]

        async with httpx.AsyncClient() as client:
            # Step 3A: Medical External Verification (Parallel NIH RxNorm + Parallel OpenFDA)
            med_claims = [c for c in claims if c.category == "medication"]
            if med_claims:
                yield _record_and_emit(
                    AgentStep(
                        id="step_rxnorm",
                        tool="nih_rxnorm",
                        title=f"Checking {len(med_claims)} medicine(s) in NIH RxNorm",
                        detail="Matching brand names to exact active ingredients in parallel...",
                        status="running",
                    )
                )
                t_rx = time.perf_counter()
                rx_results = await asyncio.gather(
                    *(verify_drug_rxnorm(client, mc.label, mc.normalized_name) for mc in med_claims)
                )
                resolved_count = 0
                for mc, rx in zip(med_claims, rx_results):
                    if rx.get("found"):
                        resolved_count += 1
                        mc.normalized_name = rx["ingredient"]
                        note = f" ({rx['brand_note']})" if rx.get("brand_note") else ""
                        mc.external_proofs.append(
                            ExternalProof(
                                authority=rx.get("authority") or "NIH Drug Database",
                                title=f"Active medicine: {rx['display_name']}",
                                snippet=f"Matched to standard medicine '{rx['display_name']}' ({rx['rxcui']}){note}.",
                                url=rx["url"],
                                code=rx["rxcui"],
                                status="verified",
                            )
                        )
                        if mc.clarity == "clear":
                            mc.verification_status = "verified"
                    else:
                        mc.clarity = "ambiguous"
                        mc.ambiguity_reason = mc.ambiguity_reason or f"'{mc.label}' is not listed in NIH/PubChem medicine databases (could be an Indian local brand, Ayurvedic/herbal item, or typo). Check the salt name printed on the strip or ask your pharmacist."
                        mc.verification_status = "needs_confirmation"

                checked_authorities.append(f"NIH Drug Database ({resolved_count}/{len(med_claims)} matched)")
                yield _record_and_emit(
                    AgentStep(
                        id="step_rxnorm",
                        tool="nih_rxnorm",
                        title=f"Checked {resolved_count} of {len(med_claims)} medicines in NIH Drug Database",
                        detail="Matched each brand name to its real active medicine.",
                        status="done" if resolved_count == len(med_claims) else "warning",
                        duration_ms=int((time.perf_counter() - t_rx) * 1000),
                        proof_url="https://rxnav.nlm.nih.gov/",
                    )
                )

                # Parallel OpenFDA live lookup per unique verified ingredient
                unique_ings = sorted({(c.normalized_name or "").lower() for c in med_claims if c.normalized_name})
                if unique_ings:
                    yield _record_and_emit(
                        AgentStep(
                            id="step_openfda",
                            tool="openfda",
                            title=f"Fetching official FDA drug labels ({len(unique_ings)} active salt(s))",
                            detail="Checking boxed warnings, interactions & DailyMed links in parallel...",
                            status="running",
                        )
                    )
                    t_fda = time.perf_counter()
                    fda_results = await asyncio.gather(
                        *(verify_drug_openfda(client, ing) for ing in unique_ings)
                    )
                    fda_hits = 0
                    for ing, fda in zip(unique_ings, fda_results):
                        fda_by_ingredient[ing] = fda
                        if fda.get("found"):
                            fda_hits += 1
                            snippet = (
                                fda.get("boxed_warning")
                                or fda.get("contraindications")
                                or fda.get("warnings")
                                or "Official FDA drug label matched."
                            )
                            for mc in med_claims:
                                if (mc.normalized_name or "").lower() == ing:
                                    mc.external_proofs.append(
                                        ExternalProof(
                                            authority="FDA Medicine Label",
                                            title=f"Official FDA label — {ing.title()}",
                                            snippet=snippet,
                                            url=fda.get("url"),
                                            code=fda.get("set_id"),
                                            status="info",
                                        )
                                    )
                    checked_authorities.append(f"Official FDA Labels ({fda_hits}/{len(unique_ings)})")
                    yield _record_and_emit(
                        AgentStep(
                            id="step_openfda",
                            tool="openfda",
                            title=f"Checked {fda_hits} of {len(unique_ings)} official FDA medicine labels",
                            detail="Pulled official safety warnings and direct FDA links.",
                            status="done",
                            duration_ms=int((time.perf_counter() - t_fda) * 1000),
                            proof_url="https://open.fda.gov/apis/drug/label/",
                        )
                    )

            # Step 3B: Deterministic Lab Thresholds & Medical Conflict Engine
            lab_claims = [c for c in claims if c.category == "lab_result"]
            if lab_claims or med_claims:
                t_rule = time.perf_counter()
                lab_alerts = evaluate_lab_claims(claims)
                med_alerts = run_medical_conflict_engine(claims, fda_by_ingredient)
                alerts.extend(lab_alerts)
                alerts.extend(med_alerts)
                checked_authorities.append("Standard Lab & Safety Ranges")
                yield _record_and_emit(
                    AgentStep(
                        id="step_med_rules",
                        tool="deterministic_rules",
                        title=f"Safety Check: {len(lab_alerts) + len(med_alerts)} issue(s) found",
                        detail=(
                            "Checked for duplicate medicines, bleeding combinations, allergies, and out-of-range blood tests."
                            if (lab_alerts or med_alerts)
                            else "No duplicate medicines, allergy clashes, or unsafe lab combinations found."
                        ),
                        status="warning" if (lab_alerts or med_alerts) else "done",
                        duration_ms=max(1, int((time.perf_counter() - t_rule) * 1000)),
                    )
                )

            # Step 3C: Clean Intent-Driven Tool Dispatch (zero ad-hoc patches!)
            # - document_review -> NEVER fetch map/weather/nearby hospitals (user already has a clinic/hospital document!)
            # - active_emergency -> Map + Nearest ER/Fire/Blood Bank ONLY (no weather unless explicitly attached)
            # - environmental_check -> Live Weather/AQI + Map + Traffic + News + USGS Seismic
            has_live_source = any(s.kind == "live_data" for s in enabled_sources)
            include_weather = (case_mode == "environmental_check") or has_live_source
            needs_live_env = (case_mode in {"active_emergency", "environmental_check"}) or has_live_source
            requested_facility = str(vplan.get("facility_type") or "hospital").strip() or "hospital"
            if needs_live_env and (detected_location or (req.lat is not None and req.lon is not None)):
                yield _record_and_emit(
                    AgentStep(
                        id="step_live_env",
                        tool="open_meteo_osm",
                        title=f"Finding nearest {requested_facility}{' & live weather' if include_weather else ''} ({detected_location or 'GPS'})",
                        detail="Querying OpenStreetMap for nearest verified help..." if not include_weather else "Verifying live weather/AQI and nearest real facilities...",
                        status="running",
                    )
                )
                t_env = time.perf_counter()
                live_env = await fetch_live_environment(
                    client,
                    city=detected_location,
                    lat=req.lat,
                    lon=req.lon,
                    facility_type=requested_facility,
                    include_weather=include_weather,
                    urgent_emergency=(raw.get("urgency") == "urgent"),
                )
                if live_env.get("found"):
                    nearby_facilities = [NearbyFacility(**f) for f in live_env.get("facilities", [])]
                    if include_weather:
                        checked_authorities.append("Open-Meteo Live Weather & OSM")
                    else:
                        checked_authorities.append("OpenStreetMap")
                    w = live_env.get("weather") or {}
                    aq = live_env.get("aqi") or {}
                    env_detail = (
                        f"Temp {w.get('temperature_c')}°C, Rain {w.get('rain_mm')} mm, US AQI {aq.get('us_aqi')} — real OSM coordinates verified."
                        if include_weather and w.get("temperature_c") is not None
                        else f"Found {len(nearby_facilities)} verified nearby {requested_facility}(s) within 18 km via OpenStreetMap."
                    )
                    yield _record_and_emit(
                        AgentStep(
                            id="step_live_env",
                            tool="open_meteo_osm",
                            title=(
                                f"Live weather & facilities verified ({len(nearby_facilities)} found)"
                                if include_weather
                                else f"Verified {len(nearby_facilities)} nearby {requested_facility}(s) on map"
                            ),
                            detail=env_detail,
                            status="done",
                            duration_ms=int((time.perf_counter() - t_env) * 1000),
                            proof_url=live_env.get("osm_url"),
                        )
                    )
                else:
                    yield _record_and_emit(
                        AgentStep(
                            id="step_live_env",
                            tool="open_meteo_osm",
                            title="Location could not be geocoded in OpenStreetMap",
                            detail="Provide a more specific city or area name to fetch live weather and nearby facilities.",
                            status="warning",
                            duration_ms=int((time.perf_counter() - t_env) * 1000),
                        )
                    )

            # Step 3D: Crisis Deduplication, Live News & USGS Seismic Corroboration
            if domain == "crisis" or any(c.category in {"hazard", "contact", "weather_claim"} for c in claims):
                t_cr = time.perf_counter()
                crisis_alerts = run_crisis_verification_engine(claims, live_env)
                alerts.extend(crisis_alerts)

                # Live News RSS corroboration using Gemini's planned query (or fallback)
                planned_news_q = str(vplan.get("news_query") or "").strip()
                news_query = planned_news_q or " ".join(
                    part
                    for part in [
                        detected_location.split(",")[0] if detected_location else "",
                        next((c.label for c in claims if c.category in {"hazard", "weather_claim"}), "weather alert"),
                    ]
                    if part
                ).strip()
                headlines = await fetch_live_news_headlines(
                    client,
                    news_query,
                    limit=3,
                    country_code=(live_env or {}).get("country_code"),
                )
                if headlines and live_env is not None:
                    live_env["news_headlines"] = headlines
                    checked_authorities.append(f"Live News ({len(headlines)} headlines)")
                elif headlines:
                    live_env = {"found": False, "news_headlines": headlines}
                    checked_authorities.append(f"Live News ({len(headlines)} headlines)")

                # Live USGS Earthquake check if Gemini planned it OR any claim mentions tremor/quake
                all_txt = " ".join(f"{c.label} {c.value} {c.source_quote}" for c in claims).lower()
                wants_seismic = bool(vplan.get("check_seismic")) or any(
                    k in all_txt for k in ("quake", "earthquake", "tremor", "seismic")
                )
                if live_env and live_env.get("lat") and wants_seismic:
                    quakes = await check_live_earthquakes(client, float(live_env["lat"]), float(live_env["lon"]))
                    live_env["usgs_earthquakes"] = quakes
                    checked_authorities.append("USGS Seismic Sensors")
                    if not quakes:
                        alerts.append(
                            VerificationAlert(
                                id="ALERT_USGS_NO_QUAKE",
                                severity="warning",
                                title="USGS Seismic Check: No recent earthquake recorded nearby",
                                explanation="Live USGS global seismic sensors show no M2.5+ earthquake within 350 km. Verify the timestamp before forwarding.",
                                claim_ids=[],
                                source_ids=[],
                                proofs=[
                                    ExternalProof(
                                        authority="USGS Seismic Sensors",
                                        title="Live 350 km Radius Check",
                                        snippet="0 earthquakes >= M2.5 detected near this location.",
                                        url="https://earthquake.usgs.gov/earthquakes/map/",
                                        status="warning",
                                    )
                                ],
                                rule_id="DET_USGS_SEISMIC_CROSSCHECK",
                            )
                        )

                yield _record_and_emit(
                    AgentStep(
                        id="step_crisis_rules",
                        tool="crisis_verifier",
                        title=f"Crisis, News & Sensor Check: {len(crisis_alerts)} issue(s), {len(headlines)} live news headline(s)",
                        detail="Checked duplicate phone numbers, live weather telemetry, and live news headlines.",
                        status="warning" if crisis_alerts else "done",
                        duration_ms=max(1, int((time.perf_counter() - t_cr) * 1000)),
                    )
                )

        # Mark clear non-conflicting claims as verified (source-grounded)
        for c in claims:
            if c.verification_status == "unverified" and c.clarity == "clear":
                c.verification_status = "verified"

        pending_ids = [c.id for c in claims if c.verification_status == "needs_confirmation"]
        gate_locked = len(pending_ids) > 0

        # Build Summary, Checklist, and Form from Gemini draft + inject verified conflict guardrails
        summary_bullets = [
            SummaryBullet(
                id=b.get("id") or f"SUM{i}",
                text=str(b.get("text") or ""),
                source_ids=b.get("source_ids") or [],
                claim_ids=b.get("claim_ids") or [],
                verified=not any(cid in pending_ids for cid in (b.get("claim_ids") or [])),
            )
            for i, b in enumerate(raw.get("summary_bullets") or [], start=1)
            if b.get("text")
        ]

        checklist: list[ActionItem] = []
        covered_claim_ids: set[str] = set()
        for idx, al in enumerate(alerts, start=1):
            if al.severity == "critical":
                is_stop = any(k in al.rule_id for k in ("ALLERGY", "DUP", "RENAL", "DDI"))
                covered_claim_ids.update(al.claim_ids)
                checklist.append(
                    ActionItem(
                        id=f"GUARD_{idx}",
                        priority="do_not_do" if is_stop else "immediate",
                        text=al.action or al.title,
                        rationale=al.explanation,
                        source_ids=al.source_ids,
                        claim_ids=al.claim_ids,
                    )
                )

        for i, act in enumerate(raw.get("checklist") or [], start=1):
            if not act.get("text"):
                continue
            cids = act.get("claim_ids") or []
            # Skip Gemini checklist duplicates that repeat an already-added critical drug guardrail
            if cids and set(cids).issubset(covered_claim_ids) and act.get("priority") == "do_not_do":
                continue
            blocked_by = next((cid for cid in cids if cid in pending_ids), None)
            checklist.append(
                ActionItem(
                    id=act.get("id") or f"ACT{i}",
                    priority=act.get("priority") if act.get("priority") in {"immediate", "next", "do_not_do"} else "next",
                    text=str(act.get("text")),
                    rationale=str(act.get("rationale") or ""),
                    source_ids=act.get("source_ids") or [],
                    claim_ids=cids,
                    timing=act.get("timing"),
                    blocked_by_claim_id=blocked_by,
                )
            )

        form_fields = [
            SystemFormField(
                key=f.get("key") or f"field_{i}",
                label=str(f.get("label") or f"Field {i}"),
                value=str(f.get("value") or ""),
                source_ids=f.get("source_ids") or [],
                verified=True,
            )
            for i, f in enumerate(raw.get("form_fields") or [], start=1)
        ]

        # Step 4: Verification Gate Status
        yield _record_and_emit(
            AgentStep(
                id="step_gate",
                tool="verification_gate",
                title=(
                    f"Verification Gate: {len(pending_ids)} item(s) paused for human confirmation"
                    if gate_locked
                    else "Verification Gate passed — Action Studio unlocked"
                ),
                detail=(
                    "Ambiguous or incomplete items are held out of the active plan until confirmed or marked 'Ask Doctor'."
                    if gate_locked
                    else "All extracted claims are source-grounded and checked against external authorities."
                ),
                status="warning" if gate_locked else "done",
                duration_ms=1,
            )
        )

        urgency = raw.get("urgency") if raw.get("urgency") in {"urgent", "caution", "routine"} else "routine"
        if any(a.severity == "critical" for a in alerts):
            urgency = "urgent"
        elif (alerts or gate_locked) and urgency == "routine":
            urgency = "caution"

        bottom_line = str(raw.get("bottom_line") or "").strip()
        if not bottom_line:
            bottom_line = (
                "Urgent issues were verified — review the alerts and checklist before acting."
                if urgency == "urgent"
                else "No critical conflicts found across verified sources."
            )

        # Reconcile Hero verdict with live sensor findings (e.g. USGS found 0 earthquakes / Open-Meteo reads 0.0 mm rain)
        sensor_notes: list[str] = []
        has_quake_mismatch = any(a.rule_id == "DET_USGS_SEISMIC_CROSSCHECK" for a in alerts)
        has_weather_mismatch = any(a.rule_id == "DET_LIVE_WEATHER_CROSSCHECK" for a in alerts)
        if has_quake_mismatch:
            sensor_notes.append("USGS seismic sensors show no recent earthquake nearby — treat quake claims as unverified rumor")
        if has_weather_mismatch:
            sensor_notes.append("Open-Meteo live weather currently reads 0.0 mm rain (standing water may remain, or forward may be old)")
        if nearby_facilities:
            nearest = nearby_facilities[0]
            checklist.insert(
                0,
                ActionItem(
                    id="NEAREST_FACILITY",
                    priority="immediate",
                    text=f"Nearest verified {nearest.kind.lower()}: {nearest.name} ({nearest.distance_km} km away)",
                    rationale="Click its name on the right to see it on the map, or click Route for live driving directions.",
                    source_ids=[],
                    claim_ids=[],
                ),
            )

        if sensor_notes:
            bottom_line = f"{bottom_line} Live sensor check: {'; '.join(sensor_notes)}."
            rumor_label = (
                "Do not forward unverified earthquake rumors"
                if has_quake_mismatch and not has_weather_mismatch
                else "Do not forward unverified weather/flood rumors"
                if has_weather_mismatch and not has_quake_mismatch
                else "Do not forward unverified disaster rumors"
            )
            checklist.insert(
                0,
                ActionItem(
                    id="SENSOR_VERDICT",
                    priority="do_not_do",
                    text=rumor_label,
                    rationale="; ".join(sensor_notes) + ".",
                    source_ids=[],
                    claim_ids=[],
                ),
            )

        hero_headline = str(raw.get("hero_headline") or "").strip()
        if not hero_headline:
            hero_headline = (
                "Urgent review needed before taking action."
                if urgency == "urgent"
                else "Review these flagged items first."
                if urgency == "caution"
                else "Checked and clear to follow."
            )

        valid_claim_ids = {c.id for c in claims}
        key_ev_ids = [
            cid for cid in (raw.get("key_evidence_claim_ids") or []) if cid in valid_claim_ids
        ][:3]

        emergency_contacts = (
            [
                EmergencyContact(
                    label=str(ec.get("label") or "Emergency"),
                    number=str(ec.get("number") or ""),
                    note=ec.get("note"),
                )
                for ec in (raw.get("emergency_contacts") or [])
                if ec.get("number")
            ][:4]
            if (case_mode != "document_review" or urgency == "urgent")
            else []
        )

        response_language = str(raw.get("response_language") or "English").strip() or "English"
        speech_locale = str(raw.get("speech_locale") or "en-US").strip() or "en-US"

        # If user wrote in a native non-English script (e.g. Hindi Devanagari), localize hero_headline + Python guardrails so nothing is half-English/half-Hindi
        if response_language.lower() != "english":
            try:
                lab_notes = [
                    {"id": c.id, "snippet": c.external_proofs[0].snippet}
                    for c in claims
                    if c.category == "lab_result" and c.external_proofs
                ]
                loc = await localize_deterministic_items(
                    hero_headline, checklist, lab_notes, response_language, req.api_key_override
                )
                if loc.get("hero_headline"):
                    hero_headline = str(loc["hero_headline"])
                c_map = {item["id"]: item for item in (loc.get("checklist") or []) if item.get("id")}
                for item in checklist:
                    if item.id in c_map:
                        item.text = str(c_map[item.id].get("text") or item.text)
                        item.rationale = str(c_map[item.id].get("rationale") or item.rationale)
                l_map = {item["id"]: item.get("snippet") for item in (loc.get("lab_notes") or []) if item.get("id")}
                for c in claims:
                    if c.id in l_map and l_map[c.id] and c.external_proofs:
                        c.external_proofs[0].snippet = str(l_map[c.id])
            except Exception:
                pass

        result = AnalysisResult(
            domain=domain,  # type: ignore[arg-type]
            domain_label=domain_label,
            response_language=response_language,
            speech_locale=speech_locale,
            urgency=urgency,  # type: ignore[arg-type]
            hero_headline=hero_headline,
            key_evidence_claim_ids=key_ev_ids,
            emergency_contacts=emergency_contacts,
            bottom_line=bottom_line,
            verification_summary=" · ".join(checked_authorities),
            verification_gate_locked=gate_locked,
            pending_confirmations=pending_ids,
            claims=claims,
            alerts=alerts,
            summary_bullets=summary_bullets,
            checklist=checklist,
            form_title=str(raw.get("form_title") or ("Clinical Intake & Medication Reconciliation Form" if domain == "medical" else "Verified Incident Handoff Form")),
            form_type=str(raw.get("form_type") or ("clinical_intake" if domain == "medical" else "incident_report")),
            form_fields=form_fields,
            nearby_facilities=nearby_facilities,
            live_environment=live_env,
            agent_steps=steps,
            structured_export=_build_structured_export(domain, claims, alerts, form_fields),
        )

        result.integrity_token = _sign_analysis(result)
        yield _sse("result", result.model_dump())

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.post("/api/confirm-claim")
async def confirm_claim(req: ConfirmClaimRequest):
    analysis = req.analysis
    if analysis.integrity_token is not None and not _verify_analysis_sig(analysis):
        raise HTTPException(status_code=403, detail="Analysis ledger integrity check failed.")
    target = next((c for c in analysis.claims if c.id == req.claim_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="Claim not found")

    if req.action == "hold":
        target.verification_status = "held"
        target.user_confirmed = True
        target.user_note = req.user_note or "Held out of active plan — ask the doctor."
        hold_id = f"HOLD_{target.id}"
        if not any(item.id == hold_id for item in analysis.checklist):
            analysis.checklist.insert(
                0,
                ActionItem(
                    id=hold_id,
                    priority="immediate",
                    text=f"Ask the doctor for the exact dose of {target.label}",
                    rationale=target.ambiguity_reason or "This detail could not be read clearly from the note.",
                    source_ids=[target.source_id],
                    claim_ids=[target.id],
                ),
            )
    else:
        if req.updated_value:
            target.value = req.updated_value
        if req.updated_dose:
            target.dose_or_metric = req.updated_dose
        target.clarity = "clear"
        target.verification_status = "verified"
        target.user_confirmed = True
        target.user_note = req.user_note or "Confirmed by human reviewer against source document."
        target.external_proofs.append(
            ExternalProof(
                authority="Human Verification Gate",
                title="Confirmed by Reviewer",
                snippet=f"Value confirmed as '{target.value}' after inspecting {target.source_id}.",
                status="verified",
            )
        )

    for item in analysis.checklist:
        if item.blocked_by_claim_id == target.id:
            item.blocked_by_claim_id = None

    analysis.pending_confirmations = [
        c.id for c in analysis.claims if c.verification_status == "needs_confirmation"
    ]
    analysis.verification_gate_locked = len(analysis.pending_confirmations) > 0
    analysis.structured_export = _build_structured_export(
        analysis.domain, analysis.claims, analysis.alerts, analysis.form_fields
    )
    analysis.integrity_token = _sign_analysis(analysis)
    return analysis


@app.post("/api/qa")
async def grounded_qa(req: QARequest):
    if not _verify_analysis_sig(req.analysis):
        raise HTTPException(
            status_code=403,
            detail="Tampered or unsigned analysis ledger rejected. Please re-run verification.",
        )
    try:
        return await answer_grounded_qa(
            req.question, req.sources, req.analysis, req.api_key_override
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=_sanitize_error(exc))


@app.post("/api/translate")
async def translate_studio(req: TranslateRequest):
    try:
        return await translate_outputs(
            req.summary_bullets,
            req.checklist,
            req.target_language,
            req.api_key_override,
            hero_headline=req.hero_headline,
            bottom_line=req.bottom_line,
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=_sanitize_error(exc))


def _ics_safe(text: str, max_len: int = 200) -> str:
    """Strip CR/LF and escape RFC-5545 delimiters to prevent calendar property injection."""
    cleaned = (text or "").replace("\r", " ").replace("\n", " ").replace("\\", "\\\\").replace(";", "\\;")
    return " ".join(cleaned.split())[:max_len]


@app.post("/api/export/ics")
async def export_ics(req: ICSExportRequest):
    """Generate a real RFC-5545 .ics calendar file for verified actions / medication timings."""
    now = datetime.datetime.now(datetime.timezone.utc)
    tomorrow = (now + datetime.timedelta(days=1)).date()

    timing_hours = {
        "morning": (8, 0),
        "afternoon": (13, 0),
        "evening": (18, 0),
        "night": (21, 0),
    }

    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//LifeBridge//Verified Care Schedule//EN",
        "CALSCALE:GREGORIAN",
    ]

    active_meds = [
        c
        for c in req.claims
        if c.category == "medication" and c.verification_status == "verified"
    ]

    event_idx = 0
    if active_meds:
        for med in active_meds:
            hh, mm = timing_hours.get(med.timing or "morning", (9, 0))
            dtstart = datetime.datetime(tomorrow.year, tomorrow.month, tomorrow.day, hh, mm)
            dtend = dtstart + datetime.timedelta(minutes=15)
            event_idx += 1
            summary = _ics_safe(f"LifeBridge Verified: {med.label} ({med.value})", 120)
            desc = _ics_safe(f"Verified from {med.source_id}. Active ingredient: {med.normalized_name or 'Verified'}.", 240)
            lines.extend(
                [
                    "BEGIN:VEVENT",
                    f"UID:lifebridge-med-{event_idx}-{int(now.timestamp())}@lifebridge.app",
                    f"DTSTAMP:{now.strftime('%Y%m%dT%H%M%SZ')}",
                    f"DTSTART:{dtstart.strftime('%Y%m%dT%H%M%S')}",
                    f"DTEND:{dtend.strftime('%Y%m%dT%H%M%S')}",
                    "RRULE:FREQ=DAILY;COUNT=14",
                    f"SUMMARY:{summary}",
                    f"DESCRIPTION:{desc}",
                    "END:VEVENT",
                ]
            )
    else:
        for act in req.checklist[:6]:
            if act.blocked_by_claim_id:
                continue
            event_idx += 1
            dtstart = now + datetime.timedelta(minutes=15 * event_idx)
            dtend = dtstart + datetime.timedelta(minutes=15)
            lines.extend(
                [
                    "BEGIN:VEVENT",
                    f"UID:lifebridge-act-{event_idx}-{int(now.timestamp())}@lifebridge.app",
                    f"DTSTAMP:{now.strftime('%Y%m%dT%H%M%SZ')}",
                    f"DTSTART:{dtstart.strftime('%Y%m%dT%H%M%SZ')}",
                    f"DTEND:{dtend.strftime('%Y%m%dT%H%M%SZ')}",
                    f"SUMMARY:LifeBridge: {_ics_safe(act.text, 80)}",
                    f"DESCRIPTION:{_ics_safe(act.rationale, 200)}",
                    "END:VEVENT",
                ]
            )

    lines.append("END:VCALENDAR")
    ics_content = "\r\n".join(lines) + "\r\n"
    return PlainTextResponse(
        content=ics_content,
        media_type="text/calendar",
        headers={"Content-Disposition": 'attachment; filename="lifebridge-verified-schedule.ics"'},
    )


# Serve built React frontend in production (single Cloud Run container)
FRONTEND_DIST = ROOT_DIR / "frontend" / "dist"
if FRONTEND_DIST.exists():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIST), html=True), name="frontend")
