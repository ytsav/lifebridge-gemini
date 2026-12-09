"""Security, bounded TTL caching, HMAC ledger integrity, and sliding-window rate limiting."""
from __future__ import annotations

from collections import OrderedDict, defaultdict, deque
import hashlib
import hmac
import json
import os
import re
import secrets
import time
import urllib.parse
from typing import Any, Generic, Optional, TypeVar

from fastapi import Request

from .models import AnalysisResult

T = TypeVar("T")

MAX_REQUEST_BYTES = 15 * 1024 * 1024  # 15 MB upload guard
RATE_LIMIT_WINDOW_S = 60
RATE_LIMIT_MAX_REQ = 15        # Burst limit per minute on Gemini AI endpoints
RATE_LIMIT_HOURLY_MAX = 80     # Hourly quota guard per IP on Gemini AI endpoints
LIVE_CONTEXT_MAX_REQ = 30      # Burst limit per minute on /api/live-context
AI_RATE_PREFIXES = ("/api/analyze", "/api/qa", "/api/translate")
RATE_LIMITED_PREFIXES = (*AI_RATE_PREFIXES, "/api/live-context")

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

_RE_API_KEY = re.compile(r"AIza[0-9A-Za-z\-_]{15,}")
_RE_QUERY_SECRET = re.compile(r"(?i)[?&]?(api[_-]?key|key|token|authorization)=([^&\s\"']+)")
_RE_BEARER = re.compile(r"(?i)Bearer\s+\S+")
_RE_LOCAL_PATH = re.compile(r"/(?:Users|home|app|var|tmp)/[^\s\"']+")
_FALLBACK_RANDOM_SECRET = secrets.token_bytes(32)


class BoundedTTLCache(Generic[T]):
    """O(1) LRU-evicting in-memory TTL cache preventing unbounded memory growth."""

    def __init__(self, maxsize: int = 256, ttl_seconds: float = 1800.0) -> None:
        self._maxsize = maxsize
        self._ttl = ttl_seconds
        self._store: OrderedDict[str, tuple[float, T]] = OrderedDict()

    def get(self, key: str) -> Optional[T]:
        entry = self._store.get(key)
        if entry is None:
            return None
        expires_at, value = entry
        if time.monotonic() > expires_at:
            self._store.pop(key, None)
            return None
        self._store.move_to_end(key)
        return value

    def set(self, key: str, value: T) -> None:
        if key in self._store:
            self._store.move_to_end(key)
        self._store[key] = (time.monotonic() + self._ttl, value)
        while len(self._store) > self._maxsize:
            self._store.popitem(last=False)

    def clear(self) -> None:
        self._store.clear()


class SlidingWindowRateLimiter:
    """Memory-bounded O(1) deque sliding-window rate limiter."""

    def __init__(self, max_clients: int = 2000) -> None:
        self._max_clients = max_clients
        self.minute_buckets: dict[str, deque[float]] = defaultdict(deque)
        self.hourly_buckets: dict[str, deque[float]] = defaultdict(deque)

    def _evict_expired(self, bucket: deque[float], cutoff: float) -> None:
        while bucket and bucket[0] < cutoff:
            bucket.popleft()

    def check_and_record(self, client_ip: str, is_ai_route: bool) -> Optional[str]:
        now = time.time()
        per_min_limit = RATE_LIMIT_MAX_REQ if is_ai_route else LIVE_CONTEXT_MAX_REQ

        if len(self.minute_buckets) > self._max_clients:
            self.minute_buckets.clear()
        min_q = self.minute_buckets[client_ip]
        self._evict_expired(min_q, now - RATE_LIMIT_WINDOW_S)
        if len(min_q) >= per_min_limit:
            return "Too many requests. Please wait a minute and try again."

        if is_ai_route:
            if len(self.hourly_buckets) > self._max_clients:
                self.hourly_buckets.clear()
            hr_q = self.hourly_buckets[client_ip]
            self._evict_expired(hr_q, now - 3600)
            if len(hr_q) >= RATE_LIMIT_HOURLY_MAX:
                return "Hourly verification limit reached for this IP. Please try again later."
            hr_q.append(now)

        min_q.append(now)
        return None

    def clear(self) -> None:
        self.minute_buckets.clear()
        self.hourly_buckets.clear()


def sanitize_error(exc: Exception) -> str:
    """Scrub API keys, auth tokens, query secrets, and local filesystem paths before returning errors."""
    msg = str(exc) or "An unexpected verification error occurred."
    msg = _RE_API_KEY.sub("[REDACTED_KEY]", msg)
    msg = _RE_QUERY_SECRET.sub("", msg)
    msg = _RE_BEARER.sub("Bearer [REDACTED]", msg)
    msg = _RE_LOCAL_PATH.sub("[internal-path]", msg)
    return msg[:320]


def resolve_client_ip(request: Request) -> str:
    """Resolve client IP without trusting attacker-spoofable leftmost X-Forwarded-For values."""
    behind_proxy = bool(
        os.getenv("K_SERVICE")
        or os.getenv("RENDER")
        or os.getenv("TRUST_PROXY", "").lower() == "true"
    )
    if behind_proxy:
        xff = request.headers.get("x-forwarded-for")
        if xff:
            parts = [p.strip() for p in xff.split(",") if p.strip()]
            if parts:
                return parts[-1]
    return request.client.host if request.client else "unknown"


def is_origin_allowed(request: Request, raw_origins: str, allowed_origins: list[str]) -> bool:
    """Verify browser Origin matches same-host or explicitly configured ALLOWED_ORIGINS."""
    origin = request.headers.get("origin")
    if not origin or raw_origins == "*":
        return True
    req_host = (request.headers.get("host") or "").lower()
    origin_host = (urllib.parse.urlparse(origin).netloc or "").lower()
    return origin in allowed_origins or bool(req_host and origin_host == req_host)


def _ledger_hmac_key() -> bytes:
    explicit = os.getenv("SESSION_HMAC_SECRET", "").strip()
    if explicit:
        return hashlib.sha256(explicit.encode("utf-8")).digest()
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if api_key and api_key != "your_gemini_api_key_here":
        return hashlib.sha256(f"{api_key}:lifebridge-ledger-v1".encode("utf-8")).digest()
    return _FALLBACK_RANDOM_SECRET


def sign_analysis(analysis: AnalysisResult) -> str:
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


def verify_analysis_sig(analysis: AnalysisResult) -> bool:
    """Constant-time verification that client/DevTools did not forge or tamper with the verified ledger."""
    if not analysis.integrity_token:
        return False
    return hmac.compare_digest(analysis.integrity_token, sign_analysis(analysis))


def ics_safe(text: str, max_len: int = 200) -> str:
    """Strip CR/LF and escape RFC-5545 delimiters to prevent calendar property injection."""
    cleaned = (text or "").replace("\r", " ").replace("\n", " ").replace("\\", "\\\\").replace(";", "\\;")
    return " ".join(cleaned.split())[:max_len]
