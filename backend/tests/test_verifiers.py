from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient

from app.main import app
from app.models import ExtractedClaim
from app.verifiers import (
    _build_salt_candidates,
    evaluate_lab_claims,
    run_crisis_verification_engine,
    run_medical_conflict_engine,
)


def test_polypharmacy_and_inr_and_warfarin_aspirin():
    claims = [
        ExtractedClaim(id="C1", category="medication", label="Warfarin", value="5mg daily", normalized_name="warfarin", source_id="S1", source_quote="Warfarin 5mg"),
        ExtractedClaim(id="C2", category="medication", label="Aspirin", value="81mg daily", normalized_name="aspirin", source_id="S1", source_quote="Aspirin 81mg"),
        ExtractedClaim(id="C3", category="medication", label="OTC Aspirin", value="as needed", normalized_name="aspirin", source_id="S1", source_quote="OTC aspirin"),
        ExtractedClaim(id="C4", category="medication", label="Metformin", value="1000mg BD", normalized_name="metformin", source_id="S1", source_quote="Metformin 1000mg"),
        ExtractedClaim(id="C5", category="medication", label="Metformin XR", value="500mg OD", normalized_name="metformin", source_id="S1", source_quote="Metformin XR 500mg"),
        ExtractedClaim(id="C6", category="lab_result", label="INR", value="3.8", numeric_value=3.8, source_id="S1", source_quote="INR 3.8"),
        ExtractedClaim(id="C7", category="lab_result", label="eGFR", value="31", numeric_value=31.0, unit="mL/min/1.73m2", source_id="S1", source_quote="eGFR 31"),
    ]
    lab_alerts = evaluate_lab_claims(claims)
    med_alerts = run_medical_conflict_engine(claims, {})
    rule_ids = {a.rule_id for a in lab_alerts + med_alerts}
    assert "LAB_THRESHOLD_INR" in rule_ids
    assert "DET_DUPLICATE_ACTIVE_INGREDIENT" in rule_ids
    assert "DET_DDI_WARFARIN_NSAID_ASPIRIN" in rule_ids
    assert "DET_RENAL_METFORMIN_EGFR_30_45" in rule_ids


def test_clean_prescription_zero_false_alarms():
    claims = [
        ExtractedClaim(id="C1", category="medication", label="Atorvastatin", value="10mg night", normalized_name="atorvastatin", source_id="S1", source_quote="Atorva 10mg"),
        ExtractedClaim(id="C2", category="medication", label="Pantoprazole", value="40mg morning", normalized_name="pantoprazole", source_id="S1", source_quote="Pan 40mg"),
        ExtractedClaim(id="C3", category="lab_result", label="eGFR", value="88", numeric_value=88.0, source_id="S1", source_quote="eGFR 88"),
    ]
    assert evaluate_lab_claims(claims) == []
    assert run_medical_conflict_engine(claims, {}) == []


def test_crisis_phone_dedup_and_weather_crosscheck():
    claims = [
        ExtractedClaim(id="C1", category="contact", label="Caller", value="9840551122", source_id="S1", source_quote="9840551122"),
        ExtractedClaim(id="C2", category="contact", label="Caller", value="+91 98405 51122", source_id="S2", source_quote="+91 98405 51122"),
        ExtractedClaim(id="C3", category="weather_claim", label="Heavy flood", value="heavy rain", source_id="S1", source_quote="heavy rain"),
    ]
    live_env = {"found": True, "location_name": "Puducherry", "weather": {"rain_mm": 0.0, "temperature_c": 27.0, "wind_kmh": 12.0}, "aqi": {"us_aqi": 70}}
    alerts = run_crisis_verification_engine(claims, live_env)
    rule_ids = {a.rule_id for a in alerts}
    assert "DET_CRISIS_DUPLICATE_PHONE" in rule_ids
    assert "DET_LIVE_WEATHER_CROSSCHECK" in rule_ids


def test_combo_brand_salt_splitting():
    cands, note = _build_salt_candidates("Glimisave M2", "glimepiride + metformin")
    assert cands[0] == "glimepiride"
    assert cands[1] == "metformin"
    assert note is not None


def test_api_health_security_headers_and_samples():
    client = TestClient(app)
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.headers.get("x-content-type-options") == "nosniff"
    assert r.headers.get("x-frame-options") == "DENY"
    assert r.headers.get("cache-control") == "no-store"
    assert "frame-ancestors 'none'" in (r.headers.get("content-security-policy") or "")
    assert "max-age=" in (r.headers.get("strict-transport-security") or "")

    # Reject malformed Content-Length safely (no 500)
    bad_len = client.get("/api/health", headers={"content-length": "not-a-number"})
    assert bad_len.status_code == 400

    samples = client.get("/api/samples").json()["samples"]
    assert len(samples) == 4
    for s in samples:
        assert client.get(f"/api/samples/{s['id']}").status_code == 200


def test_ics_calendar_export_and_crlf_sanitization():
    client = TestClient(app)
    claims = [
        ExtractedClaim(
            id="C1",
            category="medication",
            label="Telmisartan 40mg\r\nBEGIN:VEVENT",
            value="1 tab morning",
            normalized_name="telmisartan",
            timing="morning",
            source_id="S1",
            source_quote="Telmisartan 40mg",
            verification_status="verified",
        )
    ]
    r = client.post("/api/export/ics", json={"title": "Care Plan", "checklist": [], "claims": [c.model_dump() for c in claims]})
    assert r.status_code == 200
    assert "BEGIN:VCALENDAR" in r.text
    # CRLF injection blocked: only one actual VEVENT property line exists
    assert r.text.splitlines().count("BEGIN:VEVENT") == 1


def test_universal_lab_engine_and_rbs_hypoglycemia():
    claims = [
        ExtractedClaim(
            id="C1",
            category="lab_result",
            label="Random Blood Sugar (RBS)",
            value="50 mg/dL",
            numeric_value=50.0,
            unit="mg/dL",
            source_id="S1",
            source_quote="RBS - 50 mg/dL",
        ),
        ExtractedClaim(
            id="C2",
            category="lab_result",
            label="Blood Pressure",
            value="110/70 mmHg",
            plain_meaning="Normal adult resting blood pressure.",
            clinical_flag="normal",
            source_id="S1",
            source_quote="BP - 110/70",
        ),
        ExtractedClaim(
            id="C3",
            category="lab_result",
            label="TSH",
            value="18.5 mIU/L",
            numeric_value=18.5,
            unit="mIU/L",
            plain_meaning="Thyroid hormone (TSH) is high; normal is ~0.4 to 4.5 mIU/L.",
            clinical_flag="critical",
            source_id="S1",
            source_quote="TSH 18.5",
        ),
    ]
    alerts = evaluate_lab_claims(claims)
    # 1. Deterministic critical hypoglycemia catch on RBS 50 mg/dL
    assert any(a.rule_id == "LAB_THRESHOLD_BLOOD_SUGAR" and a.severity == "critical" for a in alerts)
    # 2. Universal fallback attaches plain meaning to BP and flags unlisted critical TSH
    assert claims[1].external_proofs and "Normal adult" in claims[1].external_proofs[0].snippet
    assert claims[2].verification_status == "conflict"
    assert any(a.rule_id == "CLINICAL_VITAL_RANGE" and "TSH" in a.title for a in alerts)


def test_dynamic_openfda_drug_interaction_and_allergy():
    """Verify non-hardcoded drug pairs (e.g. Sildenafil + Nitroglycerin) & unlisted allergies are caught dynamically from FDA label text."""
    claims = [
        ExtractedClaim(
            id="C1",
            category="medication",
            label="Viagra 50mg",
            value="as needed",
            normalized_name="sildenafil",
            source_id="S1",
            source_quote="Viagra 50mg",
        ),
        ExtractedClaim(
            id="C2",
            category="medication",
            label="Nitrostat",
            value="0.4mg sublingual",
            normalized_name="nitroglycerin",
            source_id="S1",
            source_quote="Nitrostat",
        ),
        ExtractedClaim(
            id="C3",
            category="allergy",
            label="Drug allergy",
            value="Severe macrolide allergy",
            source_id="S1",
            source_quote="Severe macrolide allergy",
        ),
        ExtractedClaim(
            id="C4",
            category="medication",
            label="Azithral 500",
            value="1 tab daily",
            normalized_name="azithromycin",
            source_id="S1",
            source_quote="Azithral 500",
        ),
    ]
    fda_mock = {
        "sildenafil": {
            "found": True,
            "url": "https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid=test-sild",
            "full_contraindications": "Concomitant use with organic nitrates such as nitroglycerin is contraindicated due to risk of fatal hypotension.",
            "full_interactions": "Sildenafil potentiates the hypotensive effects of nitroglycerin.",
        },
        "azithromycin": {
            "found": True,
            "url": "https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid=test-azith",
            "contraindications": "Contraindicated in patients with known hypersensitivity to azithromycin or any macrolide antibiotic.",
            "full_contraindications": "Contraindicated in patients with known hypersensitivity to azithromycin or any macrolide antibiotic.",
        },
    }
    alerts = run_medical_conflict_engine(claims, fda_mock)
    assert any(a.rule_id == "LIVE_OPENFDA_DRUG_INTERACTION" and a.severity == "critical" for a in alerts)
    assert any(a.rule_id == "DET_ALLERGY_CLASS_CONFLICT" and "Azithral" in a.title for a in alerts)


def test_hba1c_never_matches_hemoglobin_and_fda_class_boxed_warning():
    """Regression from live r/AskDocs test: HbA1c 7.1% must match HbA1c (not Hemoglobin!), and Morphine + Clonazepam must trigger FDA Boxed Warning via pharm_class_epc."""
    lab = ExtractedClaim(
        id="L1",
        category="lab_result",
        label="HbA1c",
        value="7.1%",
        numeric_value=7.1,
        unit="%",
        source_id="S1",
        source_quote="7.1 A1C",
    )
    lab_alerts = evaluate_lab_claims([lab])
    assert any(a.rule_id == "LAB_THRESHOLD_HBA1C" and a.severity == "warning" for a in lab_alerts)
    assert not any("HEMOGLOBIN" in a.rule_id for a in lab_alerts)

    meds = [
        ExtractedClaim(id="M1", category="medication", label="Morphine", value="Dose not listed", normalized_name="morphine", source_id="S1", source_quote="Morphine"),
        ExtractedClaim(id="M2", category="medication", label="Clonezepam", value="Dose not listed", normalized_name="clonazepam", source_id="S1", source_quote="Clonezepam"),
        ExtractedClaim(id="M3", category="medication", label="Albuterol", value="Rescue inhaler", normalized_name="albuterol", source_id="S1", source_quote="Albuterol"),
        ExtractedClaim(id="M4", category="medication", label="Carvedilol", value="Dose not listed", normalized_name="carvedilol", source_id="S1", source_quote="Carvedilol"),
    ]
    fda_mock = {
        "morphine": {
            "found": True,
            "url": "https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid=morph",
            "pharm_classes": [],
            "full_boxed_warning": "Concomitant use of opioids with benzodiazepines or other CNS depressants may result in profound sedation, respiratory depression, coma, and death.",
        },
        "clonazepam": {
            "found": True,
            "url": "https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid=clonaz",
            "pharm_classes": ["benzodiazepine"],
        },
        "albuterol": {
            "found": True,
            "url": "https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid=albut",
            "pharm_classes": ["beta2-adrenergic agonist"],
            "full_interactions": "Beta-receptor blocking agents and albuterol inhibit the effect of each other. Beta-blockers may produce severe bronchospasm in asthmatic patients.",
        },
        "carvedilol": {
            "found": True,
            "url": "https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid=carv",
            "pharm_classes": ["alpha-adrenergic blocker", "beta-adrenergic blocker"],
        },
    }
    ddi_alerts = run_medical_conflict_engine(meds, fda_mock)
    assert any("Morphine" in a.title and "Clonezepam" in a.title and a.severity == "critical" for a in ddi_alerts)
    assert any("Albuterol" in a.title and "Carvedilol" in a.title and a.severity == "critical" for a in ddi_alerts)


if __name__ == "__main__":
    tests = [
        test_polypharmacy_and_inr_and_warfarin_aspirin,
        test_clean_prescription_zero_false_alarms,
        test_crisis_phone_dedup_and_weather_crosscheck,
        test_combo_brand_salt_splitting,
        test_api_health_security_headers_and_samples,
        test_ics_calendar_export_and_crlf_sanitization,
        test_universal_lab_engine_and_rbs_hypoglycemia,
        test_dynamic_openfda_drug_interaction_and_allergy,
        test_hba1c_never_matches_hemoglobin_and_fda_class_boxed_warning,
    ]
    for fn in tests:
        fn()
    print(f"ALL AUTOMATED TESTS PASSED ({len(tests)}/{len(tests)})!")
