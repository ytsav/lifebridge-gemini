"""Structured FHIR/Incident JSON export, claim normalization, and verified checklist assembly."""
from __future__ import annotations

import datetime
import logging
from typing import Any

from .models import (
    ActionItem,
    ExtractedClaim,
    SourceItem,
    SummaryBullet,
    SystemFormField,
    VerificationAlert,
)

logger = logging.getLogger("lifebridge.exports")


def parse_extracted_claims(raw_claims: list[dict[str, Any]], enabled_sources: list[SourceItem]) -> list[ExtractedClaim]:
    """Validate and normalize raw Gemini claim dicts into typed ExtractedClaim models."""
    claims: list[ExtractedClaim] = []
    default_source_id = enabled_sources[0].id
    for idx, item in enumerate(raw_claims or [], start=1):
        try:
            raw_bbox = item.get("bbox")
            bbox = (
                [max(0, min(1000, int(round(float(v))))) for v in raw_bbox]
                if isinstance(raw_bbox, list) and len(raw_bbox) == 4
                else None
            )
            clarity = item.get("clarity") if item.get("clarity") in {"clear", "ambiguous", "missing_critical"} else "clear"
            clinical_flag = (
                item.get("clinical_flag")
                if item.get("clinical_flag") in {"normal", "warning", "critical", "ordered"}
                else None
            )
            claims.append(
                ExtractedClaim(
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
                    source_id=str(item.get("source_id") or default_source_id),
                    source_quote=str(item.get("source_quote") or item.get("value") or ""),
                    bbox=bbox,
                    clarity=clarity,
                    ambiguity_reason=item.get("ambiguity_reason"),
                    plain_meaning=(str(item.get("plain_meaning"))[:240] if item.get("plain_meaning") else None),
                    clinical_flag=clinical_flag,
                    verification_status="needs_confirmation" if clarity in {"ambiguous", "missing_critical"} else "unverified",
                )
            )
        except (TypeError, ValueError) as exc:
            logger.debug("Skipped malformed claim item #%d: %s", idx, exc)
    return claims


def assemble_verified_checklist(
    raw_checklist: list[dict[str, Any]],
    alerts: list[VerificationAlert],
    pending_ids: list[str],
) -> list[ActionItem]:
    """Merge deterministic critical safety guardrails ahead of Gemini's drafted action items without duplication."""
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

    for i, act in enumerate(raw_checklist or [], start=1):
        if not act.get("text"):
            continue
        cids = act.get("claim_ids") or []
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
    return checklist


def build_structured_export(
    domain: str,
    claims: list[ExtractedClaim],
    alerts: list[VerificationAlert],
    form_fields: list[SystemFormField],
) -> dict[str, Any]:
    """Build FHIR-style MedicationStatement Bundle (medical) or IncidentHandoff JSON (crisis/general)."""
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
                                if "NIH" in p.authority and p.code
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
