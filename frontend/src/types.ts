export interface SourceItem {
  id: string
  title: string
  kind: 'text' | 'image' | 'audio' | 'live_data'
  mime_type: string
  content_text?: string | null
  data_base64?: string | null
  enabled: boolean
}

export interface ExternalProof {
  authority: string
  title: string
  snippet: string
  url?: string | null
  code?: string | null
  status: 'verified' | 'warning' | 'conflict' | 'info'
}

export interface ExtractedClaim {
  id: string
  category:
    | 'medication'
    | 'lab_result'
    | 'allergy'
    | 'symptom'
    | 'hazard'
    | 'location'
    | 'contact'
    | 'weather_claim'
    | 'instruction'
  label: string
  value: string
  normalized_name?: string | null
  dose_or_metric?: string | null
  numeric_value?: number | null
  unit?: string | null
  frequency?: string | null
  timing?: 'morning' | 'afternoon' | 'evening' | 'night' | 'as_needed' | null
  source_id: string
  source_quote: string
  bbox?: [number, number, number, number] | null
  clarity: 'clear' | 'ambiguous' | 'missing_critical'
  ambiguity_reason?: string | null
  verification_status: 'verified' | 'conflict' | 'needs_confirmation' | 'unverified' | 'held'
  external_proofs: ExternalProof[]
  user_confirmed: boolean
  user_note?: string | null
}

export interface VerificationAlert {
  id: string
  severity: 'critical' | 'warning' | 'info'
  title: string
  explanation: string
  claim_ids: string[]
  source_ids: string[]
  proofs: ExternalProof[]
  rule_id: string
}

export interface SummaryBullet {
  id: string
  text: string
  source_ids: string[]
  claim_ids: string[]
  verified: boolean
}

export interface ActionItem {
  id: string
  priority: 'immediate' | 'next' | 'do_not_do'
  text: string
  rationale: string
  source_ids: string[]
  claim_ids: string[]
  timing?: string | null
  blocked_by_claim_id?: string | null
}

export interface SystemFormField {
  key: string
  label: string
  value: string
  source_ids: string[]
  verified: boolean
}

export interface NearbyFacility {
  name: string
  kind: string
  distance_km?: number | null
  lat: number
  lon: number
  maps_url: string
}

export interface AgentStep {
  id: string
  tool: string
  title: string
  detail: string
  status: 'running' | 'done' | 'warning' | 'error'
  duration_ms: number
  proof_url?: string | null
}

export interface AnalysisResult {
  domain: 'medical' | 'crisis' | 'general'
  domain_label: string
  response_language?: string
  speech_locale?: string
  urgency?: 'urgent' | 'caution' | 'routine'
  hero_headline?: string
  key_evidence_claim_ids?: string[]
  emergency_contacts?: { label: string; number: string; note?: string | null }[]
  bottom_line?: string
  verification_summary?: string
  verification_gate_locked: boolean
  pending_confirmations: string[]
  claims: ExtractedClaim[]
  alerts: VerificationAlert[]
  summary_bullets: SummaryBullet[]
  checklist: ActionItem[]
  form_title: string
  form_type: string
  form_fields: SystemFormField[]
  nearby_facilities: NearbyFacility[]
  live_environment?: Record<string, any> | null
  agent_steps: AgentStep[]
  structured_export: Record<string, any>
  integrity_token?: string | null
}

export interface SampleMeta {
  id: string
  title: string
  domain: string
  description: string
  source_count: number
}

export interface HighlightFocus {
  sourceId: string
  quote?: string
  bbox?: [number, number, number, number] | null
  claimLabel?: string
}
