"""Public verification facade re-exporting modular drug, clinical, and crisis verifiers."""
from __future__ import annotations

from .clinical_rules import (
    ALLERGY_CLASS_MAP,
    LAB_PLAIN,
    LAB_RULES,
    evaluate_lab_claims,
    run_medical_conflict_engine,
)
from .crisis_verifier import (
    HTTP_HEADERS,
    check_live_earthquakes,
    fetch_live_environment,
    fetch_live_news_headlines,
    run_crisis_verification_engine,
)
from .drug_verifier import (
    _build_salt_candidates,
    _clean_drug_token,
    verify_drug_openfda,
    verify_drug_rxnorm,
)

__all__ = [
    "ALLERGY_CLASS_MAP",
    "HTTP_HEADERS",
    "LAB_PLAIN",
    "LAB_RULES",
    "_build_salt_candidates",
    "_clean_drug_token",
    "check_live_earthquakes",
    "evaluate_lab_claims",
    "fetch_live_environment",
    "fetch_live_news_headlines",
    "run_crisis_verification_engine",
    "run_medical_conflict_engine",
    "verify_drug_openfda",
    "verify_drug_rxnorm",
]
