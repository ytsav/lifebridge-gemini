"""Live global medicine verification against NIH RxNorm, NIH PubChem, and OpenFDA Drug Labels."""
from __future__ import annotations

import logging
import re
import urllib.parse
from typing import Any, Optional

import httpx

from .security import BoundedTTLCache

logger = logging.getLogger("lifebridge.drug_verifier")

# Bounded 30-minute TTL caches eliminate redundant external API roundtrips for common medicines
_rxnorm_cache: BoundedTTLCache[dict[str, Any]] = BoundedTTLCache(maxsize=256, ttl_seconds=1800.0)
_openfda_cache: BoundedTTLCache[dict[str, Any]] = BoundedTTLCache(maxsize=256, ttl_seconds=1800.0)

_RE_DOSE_UNITS = re.compile(r"\b\d+(\.\d+)?\s*(mg|mcg|g|ml|iu|%)\b")
_RE_FORM_WORDS = re.compile(r"\b(tab|tablet|cap|capsule|syrup|inj|sr|xr|er|od|bd|tds|hs)\b")
_RE_NON_TOKEN = re.compile(r"[^a-z0-9\s\-]")
_RE_MULTI_SPACE = re.compile(r"\s+")
_RE_COMBO_SPLIT = re.compile(r"[,+/&]|\band\b", flags=re.IGNORECASE)
_RE_DIGITS_ONLY = re.compile(r"\d+")
_RE_SAFE_GENERIC = re.compile(r"[^a-zA-Z0-9\s\-]")
_RE_EPC_BRACKET = re.compile(r"\s*\[[^\]]+\]\s*")


def _clean_drug_token(name: str) -> str:
    s = name.lower().strip()
    s = _RE_DOSE_UNITS.sub("", s)
    s = _RE_FORM_WORDS.sub("", s)
    s = _RE_NON_TOKEN.sub(" ", s)
    return _RE_MULTI_SPACE.sub(" ", s).strip()


def _build_salt_candidates(raw_name: str, proposed_generic: Optional[str]) -> tuple[list[str], Optional[str]]:
    """Build live-lookup candidates dynamically from Gemini's INN salt proposal + raw name (no hardcoded brand table)."""
    candidates: list[str] = []
    cleaned_raw = _clean_drug_token(raw_name)

    if proposed_generic:
        for part in _RE_COMBO_SPLIT.split(proposed_generic):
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
    """Universal live lookup against NIH RxNorm + global NIH PubChem with bounded TTL caching."""
    candidates, brand_note = _build_salt_candidates(raw_name, proposed_generic)
    if not candidates:
        return {"found": False, "query": raw_name, "error": "Empty drug name"}

    cache_key = f"{candidates[0]}|{raw_name.lower().strip()}"
    cached = _rxnorm_cache.get(cache_key)
    if cached is not None:
        return dict(cached)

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

            if rxcui and _RE_DIGITS_ONLY.fullmatch(str(rxcui)):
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

                result = {
                    "found": True,
                    "authority": "NIH Drug Database",
                    "rxcui": str(ingredient_rxcui),
                    "ingredient": ingredient_name.lower(),
                    "display_name": ingredient_name,
                    "brand_note": brand_note,
                    "url": f"https://pubchem.ncbi.nlm.nih.gov/compound/{urllib.parse.quote(ingredient_name.lower(), safe='')}",
                }
                _rxnorm_cache.set(cache_key, result)
                return result
        except (httpx.HTTPError, ValueError) as exc:
            logger.debug("RxNorm lookup failed for '%s': %s", term, exc)
            continue

    # Global fallback: NIH PubChem covers international/India-approved salts not in US RxNorm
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
                    result = {
                        "found": True,
                        "authority": "NIH PubChem (Global)",
                        "rxcui": f"CID-{cid}",
                        "ingredient": term.lower(),
                        "display_name": term.title(),
                        "brand_note": brand_note or "Verified in global PubChem database (not listed in US FDA database — confirm strip label with pharmacist)",
                        "url": f"https://pubchem.ncbi.nlm.nih.gov/compound/{cid}",
                    }
                    _rxnorm_cache.set(cache_key, result)
                    return result
        except (httpx.HTTPError, ValueError) as exc:
            logger.debug("PubChem lookup failed for '%s': %s", term, exc)
            continue

    return {"found": False, "query": candidates[0], "brand_note": brand_note}


async def verify_drug_openfda(client: httpx.AsyncClient, generic_name: str) -> dict[str, Any]:
    """Live lookup against official OpenFDA Drug Label API with bounded TTL caching."""
    if not generic_name:
        return {"found": False}
    clean = _RE_SAFE_GENERIC.sub("", generic_name).strip()
    if not clean:
        return {"found": False}

    cache_key = clean.lower()
    cached = _openfda_cache.get(cache_key)
    if cached is not None:
        return dict(cached)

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
                    text = _RE_MULTI_SPACE.sub(" ", text).strip()
                    return (text[:max_len] + "...") if len(text) > max_len else text

                def _full_text(field: str, max_len: int = 8000) -> str:
                    vals = label.get(field)
                    if not vals:
                        return ""
                    text = " ".join(vals) if isinstance(vals, list) else str(vals)
                    return _RE_MULTI_SPACE.sub(" ", text).strip()[:max_len]

                openfda_meta = label.get("openfda") or {}
                raw_classes = list(openfda_meta.get("pharm_class_epc") or []) + list(
                    openfda_meta.get("pharm_class_cs") or []
                )
                pharm_classes: list[str] = []
                for cls_str in raw_classes:
                    base_cls = _RE_EPC_BRACKET.sub("", str(cls_str)).strip().lower()
                    if base_cls and base_cls not in pharm_classes:
                        pharm_classes.append(base_cls)

                result = {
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
                _openfda_cache.set(cache_key, result)
                return result
    except (httpx.HTTPError, ValueError) as exc:
        logger.debug("OpenFDA lookup failed for '%s': %s", clean, exc)
    return {"found": False}
