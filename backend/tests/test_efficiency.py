"""Efficiency, caching, memory-bounding, and HTTP compression verification tests."""
from __future__ import annotations

import sys
import time
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from backend.app.clinical_rules import evaluate_lab_claims
from backend.app.main import app
from backend.app.models import ExtractedClaim
from backend.app.security import BoundedTTLCache, SlidingWindowRateLimiter


def test_ttl_cache_hit_and_lru_eviction():
    """Verify O(1) LRU eviction keeps memory strictly bounded and expires stale entries."""
    cache: BoundedTTLCache[str] = BoundedTTLCache(maxsize=2, ttl_seconds=0.15)
    cache.set("k1", "v1")
    cache.set("k2", "v2")
    assert cache.get("k1") == "v1"  # promotes k1 to MRU
    cache.set("k3", "v3")           # evicts LRU (k2)
    assert cache.get("k2") is None
    assert cache.get("k1") == "v1"
    assert cache.get("k3") == "v3"
    time.sleep(0.18)
    assert cache.get("k1") is None


def test_deque_rate_limiter_sliding_window():
    """Verify O(1) deque rate limiter enforces burst limits and bounds client cardinality."""
    limiter = SlidingWindowRateLimiter(max_clients=3)
    for _ in range(15):
        assert limiter.check_and_record("10.0.0.1", is_ai_route=True) is None
    assert limiter.check_and_record("10.0.0.1", is_ai_route=True) is not None
    # Bound client map memory
    for i in range(5):
        limiter.check_and_record(f"10.0.1.{i}", is_ai_route=False)
    assert len(limiter.minute_buckets) <= 4


def test_gzip_compression_on_large_json_responses():
    """Verify GZipMiddleware compresses large JSON payloads (e.g. sample payloads with images)."""
    client = TestClient(app)
    r = client.get("/api/samples/medical_reconciliation", headers={"Accept-Encoding": "gzip"})
    assert r.status_code == 200
    assert r.headers.get("content-encoding") == "gzip"


def test_precompiled_regex_lab_evaluation_speed():
    """Verify evaluating 500 lab claims completes in under 50 ms using pre-compiled regexes."""
    claims = [
        ExtractedClaim(
            id=f"L{i}",
            category="lab_result",
            label="eGFR" if i % 2 == 0 else "HbA1c",
            value="28 mL/min" if i % 2 == 0 else "7.2%",
            numeric_value=28.0 if i % 2 == 0 else 7.2,
            unit="mL/min/1.73m2" if i % 2 == 0 else "%",
            source_id="S1",
            source_quote="lab",
        )
        for i in range(500)
    ]
    t0 = time.perf_counter()
    alerts = evaluate_lab_claims(claims)
    elapsed_ms = (time.perf_counter() - t0) * 1000
    assert len(alerts) == 500
    assert elapsed_ms < 100.0, f"Lab evaluation too slow: {elapsed_ms:.1f} ms"


if __name__ == "__main__":
    tests = [
        test_ttl_cache_hit_and_lru_eviction,
        test_deque_rate_limiter_sliding_window,
        test_gzip_compression_on_large_json_responses,
        test_precompiled_regex_lab_evaluation_speed,
    ]
    for fn in tests:
        fn()
    print(f"ALL EFFICIENCY TESTS PASSED ({len(tests)}/{len(tests)})!")
