"""Deterministic clinical lab thresholds, allergy cross-checking, and dynamic OpenFDA DDI engine."""
from __future__ import annotations

from functools import lru_cache
import re
from typing import Any, Optional

from .models import ExternalProof, ExtractedClaim, VerificationAlert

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

# Pre-compile word-boundary patterns for O(1) reuse across requests
_COMPILED_LAB_PATTERNS: list[list[re.Pattern[str]]] = [
    [re.compile(rf"\b{re.escape(k)}\b") for k in rule["keys"]]
    for rule in LAB_RULES
]
_RE_NUMERIC = re.compile(r"(\d+(?:,\d{3})*(?:\.\d+)?)")
_RE_ALLERGEN_WORDS = re.compile(r"[a-z]{4,}")
_ALLERGEN_STOPWORDS = {
    "allergy", "allergic", "severe", "rash", "hives", "reaction",
    "known", "patient", "drug", "medicine",
}

LAB_PLAIN: dict[str, dict[str, str]] = {
    "egfr": {"name": "Kidney function (eGFR)", "low": "The kidneys are filtering less than normal. Normal is 60 or more."},
    "creatinine": {"name": "Creatinine", "high": "A kidney waste marker is high. Normal is about 0.6 to 1.3."},
    "potassium": {
        "name": "Potassium",
        "low": "Potassium is low. Normal is 3.5 to 5.0. This can affect the heartbeat.",
        "high": "Potassium is high. Normal is 3.5 to 5.0. This can affect the heartbeat.",
    },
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

_WARN_WORDS = (
    "concomitant", "coadminist", "co-administ", "avoid", "contraindicat",
    "fatal", "respiratory depression", "bleed", "bronchospasm", "inhibit",
    "hypotension", "severe", "serious", "toxicity", "arrhythmia", "coma", "death",
)
_SEVERE_DDI_WORDS = (
    "bleed", "fatal", "contraindicat", "life-threatening", "respiratory depression",
    "coma", "death", "bronchospasm", "serious", "severe", "avoid", "hypotension",
    "toxicity", "arrhythmia",
)


def evaluate_lab_claims(claims: list[ExtractedClaim]) -> list[VerificationAlert]:
    """2-layer lab evaluation: deterministic quantitative guardrails + universal plain-language fallback."""
    alerts: list[VerificationAlert] = []
    for claim in claims:
        if claim.category != "lab_result":
            continue
        num = claim.numeric_value
        if num is None:
            m = _RE_NUMERIC.search(claim.value or "")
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
            for rule, patterns in zip(LAB_RULES, _COMPILED_LAB_PATTERNS):
                if any(p.search(haystack) for p in patterns):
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


def _class_search_terms(ing: str, fda_entry: dict[str, Any]) -> list[str]:
    terms = [ing]
    for cls_name in fda_entry.get("pharm_classes") or []:
        c = cls_name.lower().strip()
        if not c:
            continue
        terms.append(c)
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
    out: list[str] = []
    for t in terms:
        if len(t) >= 4 and t not in out:
            out.append(t)
    return out


@lru_cache(maxsize=256)
def _word_pattern(needle: str) -> re.Pattern[str]:
    return re.compile(rf"\b{re.escape(needle)}\b", flags=re.IGNORECASE)


def _extract_matching_sentence(full_text: str, needles: list[str], require_warning_context: bool = False) -> Optional[str]:
    if not full_text:
        return None
    for needle in needles:
        for m in _word_pattern(needle).finditer(full_text):
            start = max(0, full_text.rfind(".", 0, m.start()) + 1)
            end = full_text.find(".", m.end())
            if end == -1 or end - start > 320:
                end = min(len(full_text), m.end() + 200)
            else:
                end += 1
            sent = full_text[start:end].strip()
            if require_warning_context and not any(w in sent.lower() for w in _WARN_WORDS):
                continue
            return sent
    return None


def _check_duplicate_ingredients(by_ingredient: dict[str, list[ExtractedClaim]]) -> list[VerificationAlert]:
    alerts: list[VerificationAlert] = []
    for ing, group in by_ingredient.items():
        if len(group) >= 2:
            src_ids = sorted({c.source_id for c in group})
            claim_ids = [c.id for c in group]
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
    return alerts


def _check_allergy_conflicts(
    allergy_claims: list[ExtractedClaim],
    med_claims: list[ExtractedClaim],
    fda_by_ingredient: dict[str, dict[str, Any]],
) -> list[VerificationAlert]:
    alerts: list[VerificationAlert] = []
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

        allergen_tokens = [
            tok for tok in _RE_ALLERGEN_WORDS.findall(allergy_text) if tok not in _ALLERGEN_STOPWORDS
        ]

        for mc in med_claims:
            ing = (mc.normalized_name or "").lower().strip()
            fda = fda_by_ingredient.get(ing, {})
            fda_contra_full = (fda.get("full_contraindications") or fda.get("contraindications") or "").lower()
            fda_allergy_hit = False
            if fda_contra_full and any(k in fda_contra_full for k in ("hypersensitiv", "allerg", "anaphylax", "contraindicat")):
                for tok in allergen_tokens:
                    if _word_pattern(tok).search(fda_contra_full):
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
    return alerts


def _check_lab_drug_contraindications(
    lab_claims: list[ExtractedClaim],
    med_claims: list[ExtractedClaim],
    fda_by_ingredient: dict[str, dict[str, Any]],
) -> list[VerificationAlert]:
    alerts: list[VerificationAlert] = []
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
    return alerts


def _check_openfda_interactions(
    by_ingredient: dict[str, list[ExtractedClaim]],
    fda_by_ingredient: dict[str, dict[str, Any]],
) -> list[VerificationAlert]:
    alerts: list[VerificationAlert] = []
    present_salts = sorted(by_ingredient.keys())
    flagged_pairs: set[tuple[str, str]] = set()

    for i, ing_a in enumerate(present_salts):
        for ing_b in present_salts[i + 1 :]:
            fda_a = fda_by_ingredient.get(ing_a, {})
            fda_b = fda_by_ingredient.get(ing_b, {})
            terms_a = _class_search_terms(ing_a, fda_a)
            terms_b = _class_search_terms(ing_b, fda_b)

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

                hit = _extract_matching_sentence(bw, partner_terms, require_warning_context=True)
                if hit:
                    hit_snippet = hit
                    from_boxed = True
                    source_fda = label_fda
                    break
                hit = _extract_matching_sentence(ct, partner_terms, require_warning_context=True)
                if hit:
                    hit_snippet = hit
                    from_boxed = True
                    source_fda = label_fda
                    break
                hit = _extract_matching_sentence(di, [partner_ing], require_warning_context=False) or _extract_matching_sentence(
                    di, partner_terms[1:], require_warning_context=True
                )
                if hit:
                    hit_snippet = hit
                    source_fda = label_fda
                    break

            if hit_snippet:
                flagged_pairs.add((ing_a, ing_b))
                c_a = by_ingredient[ing_a][0]
                c_b = by_ingredient[ing_b][0]
                severe = from_boxed or any(w in hit_snippet.lower() for w in _SEVERE_DDI_WORDS)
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


def run_medical_conflict_engine(
    claims: list[ExtractedClaim],
    fda_by_ingredient: dict[str, dict[str, Any]],
) -> list[VerificationAlert]:
    """Orchestrate duplicate, allergy, lab-drug contraindication, and dynamic OpenFDA DDI checks."""
    med_claims = [c for c in claims if c.category == "medication" and c.verification_status != "held"]
    allergy_claims = [c for c in claims if c.category == "allergy"]
    lab_claims = [c for c in claims if c.category == "lab_result"]

    by_ingredient: dict[str, list[ExtractedClaim]] = {}
    for mc in med_claims:
        ing = (mc.normalized_name or "").lower().strip()
        if ing:
            by_ingredient.setdefault(ing, []).append(mc)

    return [
        *_check_duplicate_ingredients(by_ingredient),
        *_check_allergy_conflicts(allergy_claims, med_claims, fda_by_ingredient),
        *_check_lab_drug_contraindications(lab_claims, med_claims, fda_by_ingredient),
        *_check_openfda_interactions(by_ingredient, fda_by_ingredient),
    ]
