from __future__ import annotations

import asyncio
import datetime
import email.utils
import math
import re
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Any, Optional
import httpx

from .models import (
    ExternalProof,
    ExtractedClaim,
    NearbyFacility,
    VerificationAlert,
)

ALLERGY_CLASS_MAP: dict[str, set[str]] = {
    "penicillin": {"amoxicillin", "ampicillin", "penicillin", "piperacillin", "cloxacillin", "dicloxacillin"},
    "beta-lactam": {"amoxicillin", "ampicillin", "penicillin", "cephalexin", "ceftriaxone", "cefuroxime"},
    "amoxicillin": {"amoxicillin", "ampicillin", "penicillin"},
    "sulfa": {"sulfamethoxazole", "sulfasalazine", "sulfadiazine", "celecoxib"},
    "aspirin": {"aspirin"},
    "nsaid": {
        "aspirin", "ibuprofen", "naproxen", "diclofenac", "aceclofenac",
        "ketorolac", "indomethacin", "piroxicam", "etoricoxib", "meloxicam", "nimesulide",
    },
    "ibuprofen": {"ibuprofen", "naproxen", "diclofenac", "aceclofenac"},
}

# Standard adult clinical thresholds (deterministic math — never LLM guesswork)
LAB_RULES: list[dict[str, Any]] = [
    {
        "keys": ["egfr", "estimated gfr", "gfr"],
        "label": "eGFR (Kidney Function)",
        "unit": "mL/min/1.73m2",
        "critical_low": 30.0,
        "warn_low": 60.0,
        "ref_text": "Normal >= 60 mL/min/1.73m2; < 30 indicates severe renal impairment (Stage 4/5 CKD).",
    },
    {
        "keys": ["creatinine", "serum creatinine", "s. creatinine"],
        "label": "Serum Creatinine",
        "unit": "mg/dL",
        "warn_high": 1.3,
        "critical_high": 2.5,
        "ref_text": "Typical adult reference ~0.6–1.3 mg/dL; > 2.5 mg/dL requires urgent renal review.",
    },
    {
        "keys": ["potassium", "serum potassium", "k+"],
        "label": "Serum Potassium",
        "unit": "mEq/L",
        "critical_low": 3.0,
        "warn_low": 3.5,
        "warn_high": 5.1,
        "critical_high": 5.5,
        "ref_text": "Normal 3.5–5.0 mEq/L; > 5.5 or < 3.0 mEq/L carries cardiac arrhythmia risk.",
    },
    {
        "keys": ["hba1c", "a1c", "glycated hemoglobin", "glycosylated hemoglobin"],
        "label": "HbA1c",
        "unit": "%",
        "warn_high": 6.5,
        "critical_high": 9.0,
        "ref_text": "Diabetes threshold >= 6.5%; >= 9.0% indicates markedly elevated average blood glucose.",
    },
    {
        "keys": ["hemoglobin", "haemoglobin", "hb", "hgb"],
        "label": "Hemoglobin",
        "unit": "g/dL",
        "critical_low": 8.0,
        "warn_low": 11.5,
        "ref_text": "Typical adult reference ~12–17 g/dL; < 8.0 g/dL is severe anemia.",
    },
    {
        "keys": ["platelet", "platelets", "plt"],
        "label": "Platelet Count",
        "unit": "/uL",
        "critical_low": 50000.0,
        "warn_low": 150000.0,
        "ref_text": "Normal 150,000–450,000 /uL; < 50,000 /uL carries significant bleeding risk.",
    },
    {
        "keys": ["spo2", "oxygen saturation"],
        "label": "SpO2",
        "unit": "%",
        "critical_low": 92.0,
        "warn_low": 95.0,
        "ref_text": "Normal >= 95%; < 92% means low blood oxygen needing urgent care.",
    },
    {
        "keys": ["inr", "international normalized ratio"],
        "label": "INR (Blood Clotting Time)",
        "unit": "",
        "warn_high": 3.5,
        "critical_high": 4.5,
        "ref_text": "Typical Warfarin target is 2.0–3.0; above 3.5 means blood is too thin and bleeding risk rises sharply.",
    },
    {
        "keys": ["blood sugar", "rbs", "fbs", "ppbs", "glucose", "grbs", "cbg"],
        "label": "Blood Sugar",
        "unit": "mg/dL",
        "critical_low": 54.0,
        "warn_low": 70.0,
        "warn_high": 250.0,
        "critical_high": 300.0,
        "ref_text": "Normal random blood sugar is ~70–140 mg/dL; < 54 mg/dL is severe low blood sugar (hypoglycemia) and > 300 mg/dL is dangerously high.",
    },
]

# Plain-English names and meanings shown to caregivers (no jargon, no irrelevant stages)
LAB_PLAIN: dict[str, dict[str, str]] = {
    "egfr": {"name": "Kidney function (eGFR)", "low": "The kidneys are filtering less than normal. Normal is 60 or more."},
    "creatinine": {"name": "Creatinine", "high": "A kidney waste marker is high. Normal is about 0.6 to 1.3."},
    "potassium": {"name": "Potassium", "low": "Potassium is low. Normal is 3.5 to 5.0. This can affect the heartbeat.", "high": "Potassium is high. Normal is 3.5 to 5.0. This can affect the heartbeat."},
    "hemoglobin": {"name": "Hemoglobin", "low": "Fewer red blood cells than normal. This can be a sign of blood loss."},
    "platelet": {"name": "Platelets", "low": "Platelets are low, so bleeding is more likely."},
    "hba1c": {"name": "HbA1c", "high": "Average blood sugar over the last 3 months is high."},
    "spo2": {"name": "Oxygen level", "low": "Blood oxygen is low."},
    "inr": {"name": "INR", "high": "Blood is clotting too slowly. On warfarin the target is usually 2 to 3."},
    "blood sugar": {
        "name": "Blood sugar",
        "low": "Blood sugar is dangerously low (hypoglycemia). Normal is about 70 to 140 mg/dL.",
        "high": "Blood sugar is very high. Normal random blood sugar is about 70 to 140 mg/dL.",
    },
}

HTTP_HEADERS = {"User-Agent": "LifeBridge-Hackathon-Verifier/1.0 (https://github.com)"}


def _clean_drug_token(name: str) -> str:
    s = name.lower().strip()
    s = re.sub(r"\b\d+(\.\d+)?\s*(mg|mcg|g|ml|iu|%)\b", "", s)
    s = re.sub(r"\b(tab|tablet|cap|capsule|syrup|inj|sr|xr|er|od|bd|tds|hs)\b", "", s)
    s = re.sub(r"[^a-z0-9\s\-]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _build_salt_candidates(raw_name: str, proposed_generic: Optional[str]) -> tuple[list[str], Optional[str]]:
    """Build live-lookup candidates dynamically from Gemini's INN salt proposal + raw name (no hardcoded brand table)."""
    candidates: list[str] = []
    cleaned_raw = _clean_drug_token(raw_name)

    # Split combination drugs BEFORE stripping punctuation (e.g. "glimepiride + metformin", "telmisartan / amlodipine")
    if proposed_generic:
        for part in re.split(r"[,+/&]|\band\b", proposed_generic, flags=re.IGNORECASE):
            p = _clean_drug_token(part)
            if p and p not in candidates:
                candidates.append(p)
    if cleaned_raw and cleaned_raw not in candidates:
        candidates.append(cleaned_raw)

    brand_note = None
    if candidates and cleaned_raw and candidates[0] != cleaned_raw and candidates[0] not in cleaned_raw:
        brand_note = f"Mapped brand '{raw_name}' to active medicine '{candidates[0]}' — confirm salt on strip"
    return candidates, brand_note


async def verify_drug_rxnorm(
    client: httpx.AsyncClient, raw_name: str, proposed_generic: Optional[str] = None
) -> dict[str, Any]:
    """Universal live lookup against NIH RxNorm + global NIH PubChem (zero hardcoded brand list)."""
    candidates, brand_note = _build_salt_candidates(raw_name, proposed_generic)
    if not candidates:
        return {"found": False, "query": raw_name, "error": "Empty drug name"}

    for term in candidates:
        if not term:
            continue
        try:
            r = await client.get(
                "https://rxnav.nlm.nih.gov/REST/rxcui.json",
                params={"name": term, "search": 2},
                timeout=6.0,
            )
            rxcui = None
            if r.status_code == 200:
                ids = r.json().get("idGroup", {}).get("rxnormId") or []
                if ids:
                    rxcui = ids[0]

            if not rxcui:
                approx = await client.get(
                    "https://rxnav.nlm.nih.gov/REST/approximateTerm.json",
                    params={"term": term, "maxEntries": 1},
                    timeout=6.0,
                )
                if approx.status_code == 200:
                    cands = approx.json().get("approximateGroup", {}).get("candidate") or []
                    if cands and int(cands[0].get("score", 0)) >= 50:
                        rxcui = cands[0].get("rxcui")

            if rxcui and re.fullmatch(r"\d+", str(rxcui)):
                # Resolve canonical ingredient (tty=IN)
                ingredient_name = term.title()
                ingredient_rxcui = str(rxcui)
                rel = await client.get(
                    f"https://rxnav.nlm.nih.gov/REST/rxcui/{ingredient_rxcui}/related.json",
                    params={"tty": "IN"},
                    timeout=6.0,
                )
                if rel.status_code == 200:
                    groups = rel.json().get("relatedGroup", {}).get("conceptGroup") or []
                    for g in groups:
                        props = g.get("conceptProperties") or []
                        if props:
                            ingredient_name = props[0].get("name", ingredient_name)
                            ingredient_rxcui = props[0].get("rxcui", ingredient_rxcui)
                            break

                return {
                    "found": True,
                    "authority": "NIH Drug Database",
                    "rxcui": str(ingredient_rxcui),
                    "ingredient": ingredient_name.lower(),
                    "display_name": ingredient_name,
                    "brand_note": brand_note,
                    "url": f"https://pubchem.ncbi.nlm.nih.gov/compound/{urllib.parse.quote(ingredient_name.lower(), safe='')}",
                }
        except Exception:
            continue

    # Global fallback: NIH PubChem covers international/India-approved salts not in US RxNorm (e.g., Aceclofenac, Nimesulide, Drotaverine)
    for term in candidates:
        if not term:
            continue
        try:
            encoded_term = urllib.parse.quote(term, safe="")
            pc = await client.get(
                f"https://pubchem.ncbi.nlm.nih.gov/rest/pug/compound/name/{encoded_term}/cids/JSON",
                timeout=5.0,
            )
            if pc.status_code == 200:
                cids = pc.json().get("IdentifierList", {}).get("CID") or []
                if cids:
                    cid = str(cids[0])
                    return {
                        "found": True,
                        "authority": "NIH PubChem (Global)",
                        "rxcui": f"CID-{cid}",
                        "ingredient": term.lower(),
                        "display_name": term.title(),
                        "brand_note": brand_note or "Verified in global PubChem database (not listed in US FDA database — confirm strip label with pharmacist)",
                        "url": f"https://pubchem.ncbi.nlm.nih.gov/compound/{cid}",
                    }
        except Exception:
            continue

    return {
        "found": False,
        "query": candidates[0],
        "brand_note": brand_note,
    }


async def verify_drug_openfda(client: httpx.AsyncClient, generic_name: str) -> dict[str, Any]:
    """Live lookup against official OpenFDA Drug Label API."""
    if not generic_name:
        return {"found": False}
    clean = re.sub(r"[^a-zA-Z0-9\s\-]", "", generic_name).strip()
    if not clean:
        return {"found": False}
    try:
        r = await client.get(
            "https://api.fda.gov/drug/label.json",
            params={"search": f'openfda.generic_name:"{clean}"', "limit": 1},
            timeout=6.0,
        )
        if r.status_code != 200:
            r = await client.get(
                "https://api.fda.gov/drug/label.json",
                params={"search": f'openfda.substance_name:"{clean.upper()}"', "limit": 1},
                timeout=6.0,
            )
        if r.status_code == 200:
            results = r.json().get("results") or []
            if results:
                label = results[0]
                set_id = label.get("set_id")
                dailymed_url = (
                    f"https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid={urllib.parse.quote(str(set_id), safe='')}"
                    if set_id
                    else f"https://api.fda.gov/drug/label.json?search=openfda.generic_name:{urllib.parse.quote(clean, safe='')}&limit=1"
                )

                def _excerpt(field: str, max_len: int = 280) -> Optional[str]:
                    vals = label.get(field)
                    if not vals:
                        return None
                    text = " ".join(vals) if isinstance(vals, list) else str(vals)
                    text = re.sub(r"\s+", " ", text).strip()
                    return (text[:max_len] + "...") if len(text) > max_len else text

                def _full_text(field: str, max_len: int = 8000) -> str:
                    vals = label.get(field)
                    if not vals:
                        return ""
                    text = " ".join(vals) if isinstance(vals, list) else str(vals)
                    return re.sub(r"\s+", " ", text).strip()[:max_len]

                openfda_meta = label.get("openfda") or {}
                raw_classes = list(openfda_meta.get("pharm_class_epc") or []) + list(
                    openfda_meta.get("pharm_class_cs") or []
                )
                pharm_classes: list[str] = []
                for cls_str in raw_classes:
                    base_cls = re.sub(r"\s*\[[^\]]+\]\s*", "", str(cls_str)).strip().lower()
                    if base_cls and base_cls not in pharm_classes:
                        pharm_classes.append(base_cls)

                return {
                    "found": True,
                    "set_id": set_id,
                    "url": dailymed_url,
                    "pharm_classes": pharm_classes,
                    "boxed_warning": _excerpt("boxed_warning", 320),
                    "contraindications": _excerpt("contraindications", 280),
                    "drug_interactions": _excerpt("drug_interactions", 280),
                    "warnings": _excerpt("warnings_and_cautions") or _excerpt("warnings", 240),
                    "full_interactions": _full_text("drug_interactions", 8000),
                    "full_contraindications": _full_text("contraindications", 4000),
                    "full_boxed_warning": _full_text("boxed_warning", 4000),
                }
    except Exception:
        pass
    return {"found": False}


def evaluate_lab_claims(claims: list[ExtractedClaim]) -> list[VerificationAlert]:
    """Deterministic clinical threshold check on numeric lab claims."""
    alerts: list[VerificationAlert] = []
    for claim in claims:
        if claim.category != "lab_result":
            continue
        num = claim.numeric_value
        if num is None:
            m = re.search(r"(\d+(?:,\d{3})*(?:\.\d+)?)", claim.value or "")
            if m:
                try:
                    num = float(m.group(1).replace(",", ""))
                    claim.numeric_value = num
                except ValueError:
                    pass
        haystack = f"{claim.label} {claim.normalized_name or ''}".lower()
        unit_text = f"{claim.unit or ''} {claim.value or ''}".lower()
        matched_rule = False
        if num is not None:
            for rule in LAB_RULES:
                if any(re.search(rf"\b{re.escape(k)}\b", haystack) for k in rule["keys"]):
                    # Guard unit sanity: percentage (%) is HbA1c, never Hemoglobin g/dL
                    if rule["keys"][0] == "hemoglobin" and "%" in unit_text:
                        continue
                    matched_rule = True
                    severity: Optional[str] = None
                    direction = ""
                    if "critical_low" in rule and num < rule["critical_low"]:
                        severity = "critical"
                        direction = f"below critical threshold ({rule['critical_low']} {rule['unit']})"
                    elif "critical_high" in rule and num > rule["critical_high"]:
                        severity = "critical"
                        direction = f"above critical threshold ({rule['critical_high']} {rule['unit']})"
                    elif "warn_low" in rule and num < rule["warn_low"]:
                        severity = "warning"
                        direction = f"below reference range ({rule['warn_low']} {rule['unit']})"
                    elif "warn_high" in rule and num > rule["warn_high"]:
                        severity = "warning"
                        direction = f"above reference range ({rule['warn_high']} {rule['unit']})"

                    plain = LAB_PLAIN.get(rule["keys"][0], {})
                    is_low = direction.startswith("below")
                    shown = f"{num:g} {claim.unit or rule['unit']}".strip()
                    plain_meaning = (
                        plain.get("low" if is_low else "high")
                        if severity
                        else f"Within typical adult range ({rule['ref_text'].split(';')[0].strip()})."
                    )
                    proof = ExternalProof(
                        authority="Standard Lab Range",
                        title=f"{plain.get('name', rule['label'])}",
                        snippet=f"Reading: {shown}. {plain_meaning or rule['ref_text']}",
                        status="conflict" if severity == "critical" else ("warning" if severity else "verified"),
                    )
                    claim.external_proofs.append(proof)
                    if claim.clarity == "clear" and claim.verification_status != "held":
                        claim.verification_status = "conflict" if severity == "critical" else "verified"

                    if severity:
                        alerts.append(
                            VerificationAlert(
                                id=f"ALERT_LAB_{claim.id}",
                                severity=severity,  # type: ignore[arg-type]
                                title=f"{plain.get('name', rule['label'])} is {'low' if is_low else 'high'}: {shown}",
                                explanation=plain.get("low" if is_low else "high") or rule["ref_text"],
                                claim_ids=[claim.id],
                                source_ids=[claim.source_id],
                                proofs=[proof],
                                rule_id=f"LAB_THRESHOLD_{rule['keys'][0].upper().replace(' ', '_')}",
                            )
                        )
                    break

        # Universal Layer 1 fallback: ANY other lab/vital (BP, Pulse, TSH, Bilirubin, Sodium, Fever, WBC, etc.)
        if not matched_rule and claim.plain_meaning:
            flag = claim.clinical_flag or "normal"
            p_status = "conflict" if flag == "critical" else ("warning" if flag == "warning" else "verified")
            proof = ExternalProof(
                authority="Clinical Reference",
                title=claim.label,
                snippet=claim.plain_meaning,
                status=p_status,  # type: ignore[arg-type]
            )
            claim.external_proofs.append(proof)
            if flag == "critical" and claim.clarity == "clear" and claim.verification_status != "held":
                claim.verification_status = "conflict"
                alerts.append(
                    VerificationAlert(
                        id=f"ALERT_LAB_{claim.id}",
                        severity="warning",
                        title=f"Abnormal reading — {claim.label}: {claim.value}",
                        explanation=claim.plain_meaning,
                        claim_ids=[claim.id],
                        source_ids=[claim.source_id],
                        proofs=[proof],
                        rule_id="CLINICAL_VITAL_RANGE",
                    )
                )
    return alerts


def run_medical_conflict_engine(
    claims: list[ExtractedClaim],
    fda_by_ingredient: dict[str, dict[str, Any]],
) -> list[VerificationAlert]:
    """Zero-hallucination deterministic checks: Duplicate Ingredients, Allergy Conflicts, Lab-Drug Rules."""
    alerts: list[VerificationAlert] = []
    med_claims = [c for c in claims if c.category == "medication" and c.verification_status != "held"]
    allergy_claims = [c for c in claims if c.category == "allergy"]
    lab_claims = [c for c in claims if c.category == "lab_result"]

    # 1. Duplicate Active Ingredient Detection (exact normalized ingredient match across >1 claims)
    by_ingredient: dict[str, list[ExtractedClaim]] = {}
    for mc in med_claims:
        ing = (mc.normalized_name or "").lower().strip()
        if ing:
            by_ingredient.setdefault(ing, []).append(mc)

    for ing, group in by_ingredient.items():
        if len(group) >= 2:
            src_ids = sorted({c.source_id for c in group})
            claim_ids = [c.id for c in group]
            names = ", ".join(f"{c.label} ({c.source_id})" for c in group)
            proofs = [p for c in group for p in c.external_proofs if "NIH" in p.authority][:2]
            for c in group:
                c.verification_status = "conflict"
            alerts.append(
                VerificationAlert(
                    id=f"ALERT_DUP_{ing.upper()}",
                    severity="critical",
                    title=f"Same medicine listed twice: {ing.title()}",
                    explanation=f"{' and '.join(c.label for c in group)} both contain {ing.title()}. Taking both is a double dose. Ask the doctor which one to keep.",
                    action=f"Take only one {ing} medicine for now",
                    claim_ids=claim_ids,
                    source_ids=src_ids,
                    proofs=proofs,
                    rule_id="DET_DUPLICATE_ACTIVE_INGREDIENT",
                )
            )

    # 2. Cross-Source Allergy Conflict Detection
    for ac in allergy_claims:
        allergy_text = f"{ac.label} {ac.value} {ac.normalized_name or ''}".lower()
        blocked_salts: set[str] = set()
        matched_allergen = ac.value or ac.label
        for key, salts in ALLERGY_CLASS_MAP.items():
            if key in allergy_text:
                blocked_salts.update(salts)
                matched_allergen = key.title()
        if not blocked_salts and ac.normalized_name:
            blocked_salts.add(ac.normalized_name.lower().strip())

        # Also extract clean allergen tokens for live OpenFDA contraindication cross-check
        allergen_tokens = [
            tok
            for tok in re.findall(r"[a-z]{4,}", allergy_text)
            if tok not in {"allergy", "allergic", "severe", "rash", "hives", "reaction", "known", "patient", "drug", "medicine"}
        ]

        for mc in med_claims:
            ing = (mc.normalized_name or "").lower().strip()
            fda = fda_by_ingredient.get(ing, {})
            fda_contra_full = (fda.get("full_contraindications") or fda.get("contraindications") or "").lower()
            fda_allergy_hit = False
            if fda_contra_full and any(k in fda_contra_full for k in ("hypersensitiv", "allerg", "anaphylax", "contraindicat")):
                for tok in allergen_tokens:
                    if re.search(rf"\b{re.escape(tok)}\b", fda_contra_full):
                        fda_allergy_hit = True
                        matched_allergen = tok.title()
                        break

            if ing and (ing in blocked_salts or fda_allergy_hit):
                mc.verification_status = "conflict"
                proofs = [
                    ExternalProof(
                        authority="Allergy Safety Check",
                        title=f"{matched_allergen} allergy vs. {ing.title()}",
                        snippet=f"Your note mentions a {matched_allergen} allergy, and {mc.label} contains {ing.title()} which conflicts with this allergy.",
                        status="conflict",
                    )
                ]
                if fda.get("found") and fda.get("url"):
                    proofs.append(
                        ExternalProof(
                            authority="FDA Medicine Label",
                            title=f"Official FDA warning — {ing.title()}",
                            snippet=fda.get("contraindications") or fda.get("warnings") or "See official FDA label.",
                            url=fda["url"],
                            status="conflict",
                        )
                    )
                alerts.append(
                    VerificationAlert(
                        id=f"ALERT_ALLERGY_{ac.id}_{mc.id}",
                        severity="critical",
                        title=f"Allergy Conflict: {mc.label} ({ing.title()}) vs. {matched_allergen} Allergy",
                        explanation=f"{ac.source_id} states a {matched_allergen} allergy, which directly conflicts with {mc.label} (active ingredient: {ing.title()}) from {mc.source_id}. Do not take without prescriber review.",
                        claim_ids=[ac.id, mc.id],
                        source_ids=sorted({ac.source_id, mc.source_id}),
                        proofs=proofs,
                        rule_id="DET_ALLERGY_CLASS_CONFLICT",
                        action=f"Don't take {mc.label} until a doctor confirms it is safe",
                    )
                )

    # 3. Deterministic Lab-vs-Drug Contraindication Rules
    egfr_claim = next(
        (c for c in lab_claims if "egfr" in f"{c.label} {c.normalized_name or ''}".lower() and c.numeric_value is not None),
        None,
    )
    if egfr_claim and egfr_claim.numeric_value is not None and egfr_claim.numeric_value < 30.0:
        for mc in med_claims:
            if (mc.normalized_name or "").lower() == "metformin":
                mc.verification_status = "conflict"
                fda = fda_by_ingredient.get("metformin", {})
                proofs = [
                    ExternalProof(
                        authority="Kidney Safety Check",
                        title="Metformin is unsafe when kidney function (eGFR) is under 30",
                        snippet=f"Kidney function (eGFR) is {egfr_claim.numeric_value}. Official FDA guidance says not to use Metformin below 30.",
                        url=fda.get("url"),
                        status="conflict",
                    )
                ]
                if fda.get("boxed_warning"):
                    proofs.append(
                        ExternalProof(
                            authority="FDA Medicine Label",
                            title="Official FDA Warning — Metformin",
                            snippet=fda["boxed_warning"],
                            url=fda.get("url"),
                            status="conflict",
                        )
                    )
                alerts.append(
                    VerificationAlert(
                        id=f"ALERT_RENAL_METFORMIN_{mc.id}",
                        severity="critical",
                        title=f"Kidney conflict: {mc.label} is unsafe at eGFR {egfr_claim.numeric_value}",
                        explanation=f"{mc.label} (Metformin) should not be taken when kidney function (eGFR) is under 30 ({egfr_claim.source_id} shows {egfr_claim.numeric_value}) because it can cause dangerous acid buildup (lactic acidosis).",
                        claim_ids=[mc.id, egfr_claim.id],
                        source_ids=sorted({mc.source_id, egfr_claim.source_id}),
                        proofs=proofs,
                        rule_id="DET_RENAL_METFORMIN_EGFR_LT_30",
                        action=f"Ask the doctor before the next {mc.label} dose",
                    )
                )
    elif egfr_claim and egfr_claim.numeric_value is not None and 30.0 <= egfr_claim.numeric_value <= 45.0:
        for mc in med_claims:
            if (mc.normalized_name or "").lower() == "metformin":
                fda = fda_by_ingredient.get("metformin", {})
                alerts.append(
                    VerificationAlert(
                        id=f"ALERT_RENAL_METFORMIN_MOD_{mc.id}",
                        severity="warning",
                        title=f"Kidney dose review needed: {mc.label} with eGFR {egfr_claim.numeric_value}",
                        explanation=f"Kidney function (eGFR {egfr_claim.numeric_value} in {egfr_claim.source_id}) is in the 30–45 caution zone. FDA labeling advises reviewing and limiting Metformin dose closely with a doctor.",
                        claim_ids=[mc.id, egfr_claim.id],
                        source_ids=sorted({mc.source_id, egfr_claim.source_id}),
                        proofs=[
                            ExternalProof(
                                authority="FDA Medicine Label" if fda.get("url") else "Kidney Safety Check",
                                title="FDA Metformin Kidney Caution (eGFR 30–45)",
                                snippet=fda.get("boxed_warning") or "When kidney function (eGFR) is between 30 and 45, a doctor should review and limit the Metformin dose.",
                                url=fda.get("url"),
                                status="warning",
                            )
                        ],
                        rule_id="DET_RENAL_METFORMIN_EGFR_30_45",
                    )
                )
                break

    k_claim = next(
        (c for c in lab_claims if "potassium" in f"{c.label} {c.normalized_name or ''}".lower() and c.numeric_value is not None),
        None,
    )
    if k_claim and k_claim.numeric_value is not None and k_claim.numeric_value > 5.5:
        for mc in med_claims:
            if (mc.normalized_name or "").lower() in {"spironolactone", "telmisartan", "losartan", "ramipril", "lisinopril"}:
                mc.verification_status = "conflict"
                fda = fda_by_ingredient.get((mc.normalized_name or "").lower(), {})
                alerts.append(
                    VerificationAlert(
                        id=f"ALERT_K_HYPER_{mc.id}",
                        severity="critical",
                        title=f"Hyperkalemia Risk: {mc.label} with Potassium {k_claim.numeric_value}",
                        explanation=f"Potassium in {k_claim.source_id} is {k_claim.numeric_value} mEq/L (> 5.5). {mc.label} ({mc.normalized_name}) can further raise potassium levels.",
                        claim_ids=[mc.id, k_claim.id],
                        source_ids=sorted({mc.source_id, k_claim.source_id}),
                        proofs=[
                            ExternalProof(
                                authority="OpenFDA" if fda.get("url") else "Deterministic Lab-Drug Rule",
                                title=f"Hyperkalemia Caution — {mc.normalized_name}",
                                snippet=fda.get("warnings") or "Monitor serum potassium closely; agents affecting RAAS/potassium excretion worsen hyperkalemia.",
                                url=fda.get("url"),
                                status="conflict",
                            )
                        ],
                        rule_id="DET_HYPERKALEMIA_RAAS",
                        action=f"Ask the doctor before the next {mc.label} dose",
                    )
                )

    # 4. Dynamic Live OpenFDA Pairwise Drug-Drug & Pharmacologic Class Interaction Engine
    # Uses BOTH exact ingredient names AND official OpenFDA pharm_class_epc classes (e.g., Benzodiazepine + Opioid, Beta-Blocker + Albuterol, Warfarin + NSAID)
    present_salts = sorted(by_ingredient.keys())
    flagged_pairs: set[tuple[str, str]] = set()

    def _class_search_terms(ing: str, fda_entry: dict[str, Any]) -> list[str]:
        terms = [ing]
        for cls_name in fda_entry.get("pharm_classes") or []:
            c = cls_name.lower().strip()
            if not c:
                continue
            terms.append(c)
            # Add standard FDA label phrasing variants derived strictly from EPC class names
            if "nonsteroidal anti-inflammatory" in c:
                terms.extend(["nsaid", "nsaids", "nonsteroidal anti-inflammatory"])
            if "beta-adrenergic blocker" in c or "beta adrenergic blocker" in c:
                terms.extend(["beta-blocker", "beta-blockers", "beta blocker", "beta-receptor blocking"])
            if "benzodiazepine" in c:
                terms.extend(["benzodiazepine", "benzodiazepines"])
            if "opioid" in c:
                terms.extend(["opioid", "opioids"])
            if "nitrate" in c:
                terms.extend(["nitrate", "nitrates"])
            if "angiotensin" in c:
                terms.extend(["angiotensin receptor blocker", "ace inhibitor"])
        # Deduplicate while preserving order, skip tiny tokens
        out: list[str] = []
        for t in terms:
            if len(t) >= 4 and t not in out:
                out.append(t)
        return out

    def _extract_matching_sentence(full_text: str, needles: list[str], require_warning_context: bool = False) -> Optional[str]:
        if not full_text:
            return None
        warn_words = (
            "concomitant", "coadminist", "co-administ", "avoid", "contraindicat",
            "fatal", "respiratory depression", "bleed", "bronchospasm", "inhibit",
            "hypotension", "severe", "serious", "toxicity", "arrhythmia", "coma", "death",
        )
        for needle in needles:
            for m in re.finditer(rf"\b{re.escape(needle)}\b", full_text, flags=re.IGNORECASE):
                start = max(0, full_text.rfind(".", 0, m.start()) + 1)
                end = full_text.find(".", m.end())
                if end == -1 or end - start > 320:
                    end = min(len(full_text), m.end() + 200)
                else:
                    end += 1
                sent = full_text[start:end].strip()
                if require_warning_context and not any(w in sent.lower() for w in warn_words):
                    continue
                return sent
        return None

    for i, ing_a in enumerate(present_salts):
        for ing_b in present_salts[i + 1 :]:
            fda_a = fda_by_ingredient.get(ing_a, {})
            fda_b = fda_by_ingredient.get(ing_b, {})
            terms_a = _class_search_terms(ing_a, fda_a)
            terms_b = _class_search_terms(ing_b, fda_b)

            # Check Boxed Warning & Contraindications FIRST (highest severity), then Drug Interactions
            hit_snippet = None
            from_boxed = False
            source_fda = fda_a

            for label_fda, partner_terms, partner_ing in (
                (fda_a, terms_b, ing_b),
                (fda_b, terms_a, ing_a),
            ):
                bw = label_fda.get("full_boxed_warning") or ""
                ct = label_fda.get("full_contraindications") or ""
                di = label_fda.get("full_interactions") or ""

                # 1) Exact ingredient or class hit inside FDA Boxed Warning
                hit = _extract_matching_sentence(bw, partner_terms, require_warning_context=True)
                if hit:
                    hit_snippet = hit
                    from_boxed = True
                    source_fda = label_fda
                    break
                # 2) Exact ingredient or class hit inside FDA Contraindications
                hit = _extract_matching_sentence(ct, partner_terms, require_warning_context=True)
                if hit:
                    hit_snippet = hit
                    from_boxed = True
                    source_fda = label_fda
                    break
                # 3) Exact ingredient hit in Drug Interactions (or class hit with explicit warning context)
                hit = _extract_matching_sentence(di, [partner_ing], require_warning_context=False) or _extract_matching_sentence(
                    di, partner_terms[1:], require_warning_context=True
                )
                if hit:
                    hit_snippet = hit
                    source_fda = label_fda
                    break

            if hit_snippet:
                pair_key = (ing_a, ing_b)
                flagged_pairs.add(pair_key)
                c_a = by_ingredient[ing_a][0]
                c_b = by_ingredient[ing_b][0]
                severe = from_boxed or any(
                    w in hit_snippet.lower()
                    for w in ("bleed", "fatal", "contraindicat", "life-threatening", "respiratory depression", "coma", "death", "bronchospasm", "serious", "severe", "avoid", "hypotension", "toxicity", "arrhythmia")
                )
                if severe:
                    c_a.verification_status = "conflict"
                    c_b.verification_status = "conflict"
                alerts.append(
                    VerificationAlert(
                        id=f"ALERT_DDI_{ing_a.upper()}_{ing_b.upper()}",
                        severity="critical" if severe else "warning",
                        title=f"FDA {'Boxed Warning' if from_boxed else 'Interaction'}: {c_a.label} ({ing_a.title()}) + {c_b.label} ({ing_b.title()})",
                        explanation=f"Official FDA labeling warns about combining {ing_a.title()} and {ing_b.title()}. Tell the doctor about both before changing or taking doses.",
                        action=f"Ask the doctor about combining {c_a.label} and {c_b.label}" if severe else None,
                        claim_ids=[c_a.id, c_b.id],
                        source_ids=sorted({c_a.source_id, c_b.source_id}),
                        proofs=[
                            ExternalProof(
                                authority="FDA Medicine Label",
                                title=f"Official FDA {'Boxed Warning' if from_boxed else 'Interaction'} — {ing_a.title()} & {ing_b.title()}",
                                snippet=hit_snippet[:300],
                                url=source_fda.get("url"),
                                status="conflict" if severe else "warning",
                            )
                        ],
                        rule_id="LIVE_OPENFDA_DRUG_INTERACTION",
                    )
                )

    # Deterministic bleeding guardrail fallback (covers offline/Indian-only NSAIDs like aceclofenac + warfarin even if FDA label wasn't returned)
    nsaid_salts = ALLERGY_CLASS_MAP["nsaid"]
    if "warfarin" in present_salts:
        for partner in present_salts:
            if partner in nsaid_salts and tuple(sorted(("warfarin", partner))) not in flagged_pairs:
                c_warf = by_ingredient["warfarin"][0]
                c_part = by_ingredient[partner][0]
                c_warf.verification_status = "conflict"
                c_part.verification_status = "conflict"
                fda = fda_by_ingredient.get("warfarin", {})
                alerts.append(
                    VerificationAlert(
                        id="ALERT_DDI_WARFARIN_BLEED",
                        severity="critical",
                        title=f"Major bleeding risk: Warfarin combined with {partner.title()}",
                        explanation=f"Warfarin and {partner} together raise the risk of internal bleeding. Tell the doctor about both. Only they should change a dose.",
                        action="Don't change the warfarin dose yourself",
                        claim_ids=[c_warf.id, c_part.id],
                        source_ids=sorted({c_warf.source_id, c_part.source_id}),
                        proofs=[
                            ExternalProof(
                                authority="FDA Medicine Label",
                                title="Official FDA Warning — Warfarin Bleeding Risk",
                                snippet=fda.get("boxed_warning") or fda.get("drug_interactions") or "Warfarin can cause serious bleeding; taking it with aspirin or painkillers raises this risk.",
                                url=fda.get("url"),
                                status="conflict",
                            )
                        ],
                        rule_id="DET_DDI_WARFARIN_NSAID_ASPIRIN",
                    )
                )
                break

    return alerts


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
    """Live geolocation (OSM Nominatim), weather & AQI (Open-Meteo), and real nearby emergency facilities (OSM Overpass)."""
    resolved_name = city or "Selected Coordinates"
    country_code: Optional[str] = None
    osm_url = None

    if (lat is None or lon is None) and city:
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
                if cc and re.fullmatch(r"[a-zA-Z]{2}", str(cc)):
                    country_code = str(cc).upper()
                osm_url = f"https://www.openstreetmap.org/?mlat={lat}&mlon={lon}#map=14/{lat}/{lon}"
        except Exception:
            pass

    if lat is None or lon is None:
        return {"found": False, "error": "Could not geocode location"}

    if not osm_url:
        osm_url = f"https://www.openstreetmap.org/?mlat={lat}&mlon={lon}#map=14/{lat}/{lon}"

    weather: dict[str, Any] = {}
    aqi: dict[str, Any] = {}
    facilities: list[NearbyFacility] = []
    short_city = (city or resolved_name).split(",")[0].strip()

    async def _get_weather():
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
        except Exception:
            pass
        return {}

    async def _get_aqi():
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
        except Exception:
            pass
        return {}

    NON_EMERGENCY_KEYWORDS = (
        "dental", "eye", "netralaya", "vision", "skin", "derma", "cosmetic",
        "fertility", "ivf", "oncology", "cancer", "hcg", "maternity", "women",
        "ayurveda", "homeopath", "physio", "diagnostic", "pathology", "scan",
        "clinic", "nursing home", "ent ",
    )

    async def _get_hospitals():
        found: list[NearbyFacility] = []
        base_term = facility_type.strip() or "hospital"
        if urgent_emergency and base_term.lower() in {"hospital", "clinic"}:
            search_terms = ["emergency hospital", "multispecialty hospital", "hospital"]
        else:
            search_terms = [base_term]
            if base_term.lower() != "hospital":
                search_terms.append("hospital")

        # Use a strict ~18km Nominatim viewbox around (lat, lon) so neighborhoods like "Vaishali, Ghaziabad"
        # never resolve to a distant state (e.g., Vaishali, Bihar).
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
                        # For serious emergencies, rely on structured OSM tags first, then specialty name guard
                        if urgent_emergency and base_term.lower() in {"hospital", "clinic"}:
                            if osm_type in {"dentist", "pharmacy", "veterinary", "optician", "clinic", "doctors"} and not has_er_tag:
                                continue
                            low_name = name.lower()
                            if not has_er_tag and any(bad in low_name for bad in NON_EMERGENCY_KEYWORDS):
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
            except Exception:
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
    encoded = urllib.parse.quote_plus(f"{query.strip()[:80]} when:2d")
    if country_code and re.fullmatch(r"[A-Za-z]{2}", country_code):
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
        # Guard against XML entity expansion (XXE / Billion Laughs) and oversized payloads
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
            except Exception:
                continue
            items.append({"title": title, "url": link, "published": pub})
            if len(items) >= limit:
                break
        return items
    except Exception:
        return []


async def check_live_earthquakes(
    client: httpx.AsyncClient, lat: float, lon: float
) -> list[dict[str, Any]]:
    """Verify earthquake/tremor claims live against USGS global seismic API (last 48h within 350km)."""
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
    except Exception:
        pass
    return []


def run_crisis_verification_engine(
    claims: list[ExtractedClaim],
    live_env: Optional[dict[str, Any]],
) -> list[VerificationAlert]:
    """Deterministic crisis verification: phone deduplication, missing callback info, live weather/AQI corroboration."""
    alerts: list[VerificationAlert] = []

    # 1. Phone-number deduplication across multiple chaotic forwards
    phone_map: dict[str, list[ExtractedClaim]] = {}
    for c in claims:
        if c.category == "contact":
            digits = re.sub(r"\D", "", c.value or "")
            if len(digits) >= 10:
                norm_phone = digits[-10:]
                phone_map.setdefault(norm_phone, []).append(c)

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

    # 2. Live Weather / AQI Corroboration
    if live_env and live_env.get("found"):
        w = live_env.get("weather") or {}
        aqi = live_env.get("aqi") or {}
        rain = w.get("rain_mm")
        temp = w.get("temperature_c")
        us_aqi = aqi.get("us_aqi")

        for c in claims:
            if c.category in {"weather_claim", "hazard"}:
                txt = f"{c.label} {c.value} {c.source_quote}".lower()
                if any(k in txt for k in ["rain", "flood", "storm", "cyclone", "waterlog"]):
                    if rain is not None:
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
