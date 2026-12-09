from __future__ import annotations

from typing import Any, Literal, Optional
from pydantic import BaseModel, Field, field_validator


def _check_safe_http_url(v: Optional[str]) -> Optional[str]:
    if v is None or v == "":
        return v
    s = v.strip()
    if len(s) > 2048 or not (s.startswith("https://") or s.startswith("http://")):
        raise ValueError("URL must use http:// or https:// protocol.")
    return s


class SourceItem(BaseModel):
    id: str = Field(..., max_length=32)
    title: str = Field(..., max_length=200)
    kind: Literal["text", "image", "audio", "live_data"]
    mime_type: str = Field(default="text/plain", max_length=80)
    content_text: Optional[str] = Field(default=None, max_length=60_000)
    data_base64: Optional[str] = None
    enabled: bool = True


class ExternalProof(BaseModel):
    authority: str = Field(..., max_length=120)
    title: str = Field(..., max_length=240)
    snippet: str = Field(..., max_length=1200)
    url: Optional[str] = None
    code: Optional[str] = Field(default=None, max_length=80)
    status: Literal["verified", "warning", "conflict", "info"] = "verified"

    @field_validator("url")
    @classmethod
    def validate_url(cls, v: Optional[str]) -> Optional[str]:
        return _check_safe_http_url(v)


class ExtractedClaim(BaseModel):
    id: str
    category: Literal[
        "medication",
        "lab_result",
        "allergy",
        "symptom",
        "hazard",
        "location",
        "contact",
        "weather_claim",
        "instruction",
    ]
    label: str
    value: str
    normalized_name: Optional[str] = None
    dose_or_metric: Optional[str] = None
    numeric_value: Optional[float] = None
    unit: Optional[str] = None
    frequency: Optional[str] = None
    timing: Optional[Literal["morning", "afternoon", "evening", "night", "as_needed"]] = None
    source_id: str
    source_quote: str
    bbox: Optional[list[int]] = None  # [ymin, xmin, ymax, xmax] on 0..1000 scale
    clarity: Literal["clear", "ambiguous", "missing_critical"] = "clear"
    ambiguity_reason: Optional[str] = None
    plain_meaning: Optional[str] = Field(default=None, max_length=240)
    clinical_flag: Optional[Literal["normal", "warning", "critical", "ordered"]] = None
    verification_status: Literal[
        "verified", "conflict", "needs_confirmation", "unverified", "held"
    ] = "unverified"
    external_proofs: list[ExternalProof] = Field(default_factory=list)
    user_confirmed: bool = False
    user_note: Optional[str] = None


class VerificationAlert(BaseModel):
    id: str
    severity: Literal["critical", "warning", "info"]
    title: str
    explanation: str
    claim_ids: list[str] = Field(default_factory=list)
    source_ids: list[str] = Field(default_factory=list)
    proofs: list[ExternalProof] = Field(default_factory=list)
    rule_id: str
    action: Optional[str] = None  # plain-English instruction used in the checklist


class SummaryBullet(BaseModel):
    id: str
    text: str
    source_ids: list[str] = Field(default_factory=list)
    claim_ids: list[str] = Field(default_factory=list)
    verified: bool = True


class ActionItem(BaseModel):
    id: str
    priority: Literal["immediate", "next", "do_not_do"]
    text: str
    rationale: str
    source_ids: list[str] = Field(default_factory=list)
    claim_ids: list[str] = Field(default_factory=list)
    timing: Optional[str] = None
    blocked_by_claim_id: Optional[str] = None


class SystemFormField(BaseModel):
    key: str
    label: str
    value: str
    source_ids: list[str] = Field(default_factory=list)
    verified: bool = True


class NearbyFacility(BaseModel):
    name: str = Field(..., max_length=200)
    kind: str = Field(..., max_length=80)
    distance_km: Optional[float] = None
    lat: float = Field(..., ge=-90.0, le=90.0)
    lon: float = Field(..., ge=-180.0, le=180.0)
    maps_url: str

    @field_validator("maps_url")
    @classmethod
    def validate_maps_url(cls, v: str) -> str:
        res = _check_safe_http_url(v)
        if not res:
            raise ValueError("maps_url must be a valid http(s) URL.")
        return res


class AgentStep(BaseModel):
    id: str
    tool: str
    title: str
    detail: str
    status: Literal["running", "done", "warning", "error"]
    duration_ms: int = 0
    proof_url: Optional[str] = None

    @field_validator("proof_url")
    @classmethod
    def validate_proof_url(cls, v: Optional[str]) -> Optional[str]:
        return _check_safe_http_url(v)


class AnalyzeRequest(BaseModel):
    sources: list[SourceItem] = Field(..., max_length=10)
    city_hint: Optional[str] = Field(default=None, max_length=120)
    lat: Optional[float] = Field(default=None, ge=-90.0, le=90.0)
    lon: Optional[float] = Field(default=None, ge=-180.0, le=180.0)
    api_key_override: Optional[str] = Field(default=None, max_length=120)


class EmergencyContact(BaseModel):
    label: str
    number: str
    note: Optional[str] = None


class AnalysisResult(BaseModel):
    domain: Literal["medical", "crisis", "general"]
    domain_label: str = Field(..., max_length=120)
    response_language: str = Field(default="English", max_length=40)
    speech_locale: str = Field(default="en-US", max_length=20)
    urgency: Literal["urgent", "caution", "routine"] = "routine"
    hero_headline: str = Field(default="", max_length=300)
    key_evidence_claim_ids: list[str] = Field(default_factory=list, max_length=10)
    emergency_contacts: list[EmergencyContact] = Field(default_factory=list, max_length=10)
    bottom_line: str = Field(default="", max_length=800)
    verification_summary: str = Field(default="", max_length=400)
    verification_gate_locked: bool
    pending_confirmations: list[str] = Field(default_factory=list, max_length=40)
    claims: list[ExtractedClaim] = Field(default_factory=list, max_length=60)
    alerts: list[VerificationAlert] = Field(default_factory=list, max_length=40)
    summary_bullets: list[SummaryBullet] = Field(default_factory=list, max_length=30)
    checklist: list[ActionItem] = Field(default_factory=list, max_length=40)
    form_title: str = Field(..., max_length=160)
    form_type: str = Field(..., max_length=60)
    form_fields: list[SystemFormField] = Field(default_factory=list, max_length=30)
    nearby_facilities: list[NearbyFacility] = Field(default_factory=list, max_length=15)
    live_environment: Optional[dict[str, Any]] = None
    agent_steps: list[AgentStep] = Field(default_factory=list, max_length=20)
    structured_export: dict[str, Any] = Field(default_factory=dict)
    integrity_token: Optional[str] = Field(default=None, max_length=128)


class ConfirmClaimRequest(BaseModel):
    analysis: AnalysisResult
    claim_id: str = Field(..., max_length=64)
    action: Literal["confirm", "edit", "hold"]
    updated_value: Optional[str] = Field(default=None, max_length=200)
    updated_dose: Optional[str] = Field(default=None, max_length=100)
    user_note: Optional[str] = Field(default=None, max_length=300)


class QARequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=1000)
    sources: list[SourceItem] = Field(..., max_length=10)
    analysis: AnalysisResult
    api_key_override: Optional[str] = Field(default=None, max_length=120)


class TranslateRequest(BaseModel):
    hero_headline: Optional[str] = Field(default=None, max_length=300)
    bottom_line: Optional[str] = Field(default=None, max_length=800)
    summary_bullets: list[SummaryBullet] = Field(..., max_length=40)
    checklist: list[ActionItem] = Field(..., max_length=40)
    target_language: str = Field(default="Hindi", pattern=r"^[A-Za-z][A-Za-z\s\-]{1,31}$")
    api_key_override: Optional[str] = Field(default=None, max_length=120)


class LiveContextRequest(BaseModel):
    city: Optional[str] = Field(default=None, max_length=120)
    lat: Optional[float] = Field(default=None, ge=-90.0, le=90.0)
    lon: Optional[float] = Field(default=None, ge=-180.0, le=180.0)


class ICSExportRequest(BaseModel):
    title: str = Field(default="LifeBridge Verified Care Schedule", max_length=120)
    checklist: list[ActionItem] = Field(..., max_length=40)
    claims: list[ExtractedClaim] = Field(default_factory=list, max_length=50)
