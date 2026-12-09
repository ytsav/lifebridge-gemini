import React, { useEffect, useState } from 'react'
import {
  Calendar,
  Check,
  ChevronDown,
  ChevronRight,
  Copy,
  ExternalLink,
  Loader2,
  MessageCircle,
  Phone,
  Send,
  ShieldCheck,
  X,
} from 'lucide-react'
import type { AgentStep, AnalysisResult, ExtractedClaim, HighlightFocus, SourceItem } from '../types'

export type BottomDrawer = 'medicines' | 'labs' | 'alerts' | 'doctor' | null

interface WorkspaceViewProps {
  sources: SourceItem[]
  agentSteps: AgentStep[]
  isRunning: boolean
  analysis: AnalysisResult | null
  errorMessage: string | null
  redactPII: boolean
  translation: {
    hero_headline?: string
    bottom_line?: string
    checklist: Record<string, { text: string; rationale: string }>
  } | null
  openDrawer: BottomDrawer
  onSetOpenDrawer: (d: BottomDrawer) => void
  onDownloadICS: () => void
  onJumpToSource: (focus: HighlightFocus) => void
  onConfirmClaim: (
    claimId: string,
    action: 'confirm' | 'edit' | 'hold',
    updatedValue?: string
  ) => Promise<void>
  onAskQA: (question: string) => Promise<{
    answer: string
    cited_source_ids: string[]
    cited_claim_ids: string[]
  }>
}

function redactText(text: string, enabled: boolean): string {
  if (!enabled) return text
  return text
    .replace(/(?:\+\d{1,3}[\s-]?)?(?:\(\d{2,4}\)[\s-]?|\b\d{3,5}[\s-]?)\d{3,5}[\s-]?\d{3,5}\b/g, '[redacted phone]')
    .replace(/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/g, '[redacted email]')
    .replace(/\b([A-Z]\.\s*[A-Z][a-z]+)\b/g, '[redacted name]')
}

function safeHttpUrl(url?: string | null): string | undefined {
  if (!url) return undefined
  try {
    const parsed = new URL(url)
    if (parsed.protocol === 'https:' || parsed.protocol === 'http:') {
      return parsed.toString()
    }
  } catch {
    return undefined
  }
  return undefined
}

export const WorkspaceView: React.FC<WorkspaceViewProps> = ({
  sources,
  agentSteps,
  isRunning,
  analysis,
  errorMessage,
  redactPII,
  translation,
  openDrawer,
  onSetOpenDrawer,
  onDownloadICS,
  onJumpToSource,
  onConfirmClaim,
  onAskQA,
}) => {
  const [activePillId, setActivePillId] = useState<string | null>(null)
  const [showSteps, setShowSteps] = useState(false)
  const [expandedProofId, setExpandedProofId] = useState<string | null>(null)
  const [mapFocus, setMapFocus] = useState<{ lat: number; lon: number; label: string } | null>(null)
  const [copiedER, setCopiedER] = useState(false)
  const [editingClaimId, setEditingClaimId] = useState<string | null>(null)
  const [editValue, setEditValue] = useState('')
  const [confirmingId, setConfirmingId] = useState<string | null>(null)
  const [checkedItems, setCheckedItems] = useState<Record<string, boolean>>({})
  const [editedForm, setEditedForm] = useState<Record<string, string>>({})

  const [qaInput, setQaInput] = useState('')
  const [qaLoading, setQaLoading] = useState(false)
  const [qaHistory, setQaHistory] = useState<
    { q: string; answer: string; cited_source_ids: string[] }[]
  >([])

  useEffect(() => {
    setActivePillId(null)
    setShowSteps(false)
    setMapFocus(null)
    setCheckedItems({})
    if (analysis) {
      const map: Record<string, string> = {}
      analysis.form_fields.forEach((f) => (map[f.key] = f.value))
      setEditedForm(map)
    }
  }, [analysis])

  const meds = analysis?.claims.filter((c) => c.category === 'medication') || []
  const labs = analysis?.claims.filter((c) => c.category === 'lab_result') || []
  const claimsById = new Map((analysis?.claims || []).map((c) => [c.id, c]))
  const sourceLabel = (sid: string) => {
    const s = sources.find((x) => x.id === sid)
    if (!s) return 'your note'
    const isAutoFile = /^(screenshot|img[_-]|pxl[_-]|whatsapp image|photo|image\b|scan)/i.test(s.title.trim())
    if (sources.length === 1) {
      if (s.kind === 'image') return isAutoFile ? 'your photo' : s.title.replace(/\.(png|jpg|jpeg|webp|gif)$/i, '').replace(/_/g, ' ')
      if (s.kind === 'audio') return 'your voice note'
      if (s.mime_type === 'application/pdf') return 'your PDF'
      if (s.kind === 'text') return 'your note'
    }
    if (isAutoFile && s.kind === 'image') return `photo (${s.id})`
    return s.title.replace(/\.(png|jpg|jpeg|webp|gif|pdf|txt|webm|mp3)$/i, '').replace(/_/g, ' ')
  }

  const pendingClaims =
    analysis?.claims.filter((c) => c.verification_status === 'needs_confirmation') || []

  // Collect deduplicated official proofs (NIH RxNorm, OpenFDA, Open-Meteo, Clinical Rules) for any checklist item
  const getProofsForAction = (claimIds: string[]) => {
    const out: { authority: string; title: string; snippet: string; url?: string | null; code?: string | null }[] = []
    const seen = new Set<string>()
    for (const cid of claimIds) {
      const c = claimsById.get(cid)
      if (!c) continue
      for (const p of c.external_proofs) {
        const key = `${p.authority}:${p.url || p.title}`
        if (!seen.has(key)) {
          seen.add(key)
          out.push(p)
        }
      }
    }
    if (analysis) {
      for (const al of analysis.alerts) {
        if (al.claim_ids.some((id) => claimIds.includes(id))) {
          for (const p of al.proofs) {
            const key = `${p.authority}:${p.url || p.title}`
            if (!seen.has(key)) {
              seen.add(key)
              out.push(p)
            }
          }
        }
      }
    }
    return out
  }

  // Hero proof chips: strictly use Gemini's key_evidence_claim_ids that prove the headline!
  const heroEvidenceClaims: ExtractedClaim[] = (() => {
    if (!analysis) return []
    const byId = new Map(analysis.claims.map((c) => [c.id, c]))
    const picked = (analysis.key_evidence_claim_ids || [])
      .map((id) => byId.get(id))
      .filter((c): c is ExtractedClaim => !!c)
    if (picked.length > 0) return picked.slice(0, 3)
    return analysis.claims
      .filter((c) => c.verification_status === 'conflict' || c.category === 'symptom')
      .slice(0, 3)
  })()

  // One unified, deduped action list sorted by urgency: immediate -> do_not_do -> next
  const orderedActions = analysis
    ? [
        ...analysis.checklist.filter((c) => c.priority === 'immediate'),
        ...analysis.checklist.filter((c) => c.priority === 'do_not_do'),
        ...analysis.checklist.filter((c) => c.priority === 'next'),
      ]
    : []

  const totalSec = (
    agentSteps.reduce((acc, s) => acc + (s.duration_ms || 0), 0) / 1000
  ).toFixed(1)

  const buildShareText = () => {
    if (!analysis) return ''
    const lines = [
      analysis.hero_headline || analysis.domain_label,
      analysis.bottom_line || '',
    ]
    if (analysis.nearby_facilities.length > 0) {
      const f = analysis.nearby_facilities[0]
      lines.push('', `Nearest verified ${f.kind.toLowerCase()}: ${f.name} (${f.distance_km} km)`, f.maps_url)
    }
    if (analysis.emergency_contacts && analysis.emergency_contacts.length > 0) {
      lines.push(
        '',
        'Emergency numbers: ' +
          analysis.emergency_contacts.map((e) => `${e.label}: ${e.number}`).join(' | ')
      )
    }
    if (analysis.alerts.length > 0) {
      lines.push('', 'Verified alerts:', ...analysis.alerts.slice(0, 3).map((a) => `- ${a.title}`))
    }
    return redactText(lines.join('\n'), redactPII)
  }

  const handleCopyER = () => {
    if (!analysis) return
    navigator.clipboard?.writeText(buildShareText())
    setCopiedER(true)
    setTimeout(() => setCopiedER(false), 2000)
  }

  const handleShareWhatsApp = () => {
    const text = buildShareText()
    if (!text) return
    window.open(`https://wa.me/?text=${encodeURIComponent(text)}`, '_blank', 'noopener,noreferrer')
  }

  const handleConfirm = async (
    claim: ExtractedClaim,
    action: 'confirm' | 'edit' | 'hold',
    val?: string
  ) => {
    setConfirmingId(claim.id)
    try {
      await onConfirmClaim(claim.id, action, val)
      setEditingClaimId(null)
    } finally {
      setConfirmingId(null)
    }
  }

  const handleDownloadJSON = () => {
    if (!analysis) return
    const blob = new Blob([JSON.stringify(analysis.structured_export, null, 2)], {
      type: 'application/json',
    })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `lifebridge-${analysis.domain}.json`
    a.click()
    URL.revokeObjectURL(url)
  }

  const handleSendQA = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!qaInput.trim() || !analysis || qaLoading) return
    const q = qaInput.trim()
    setQaInput('')
    setQaLoading(true)
    try {
      const res = await onAskQA(q)
      setQaHistory((prev) => [
        ...prev,
        { q, answer: res.answer, cited_source_ids: res.cited_source_ids || [] },
      ])
    } catch (err: any) {
      setQaHistory((prev) => [
        ...prev,
        { q, answer: err.message || 'Could not answer.', cited_source_ids: [] },
      ])
    } finally {
      setQaLoading(false)
    }
  }

  const heroTheme =
    analysis?.urgency === 'urgent'
      ? {
          card: 'bg-[#FDF2F0] border-[#F0D3CE]',
          eyebrow: 'text-[#B42318]',
          eyebrowText: 'Act now',
        }
      : analysis?.urgency === 'caution'
      ? {
          card: 'bg-[#FDF7E7] border-[#EED8A1]',
          eyebrow: 'text-[#8A5300]',
          eyebrowText: 'Review first',
        }
      : {
          card: 'bg-[#EEF6F2] border-[#C8E4D8]',
          eyebrow: 'text-[#0F5C4D]',
          eyebrowText: 'Looks clear',
        }

  return (
    <div className="space-y-4 pb-14">
      {errorMessage && (
        <div className="rounded-xl border border-[#F0D3CE] bg-[#FDF2F0] px-5 py-4 text-sm text-[#B42318]">
          <p className="font-semibold">Verification stopped</p>
          <p className="mt-1 opacity-90">{errorMessage}</p>
        </div>
      )}

      {isRunning && (
        <div
          role="status"
          aria-live="polite"
          className="rounded-xl border border-line bg-surface p-5 space-y-3"
        >
          <div className="flex items-center gap-2 text-sm font-medium text-ink">
            <Loader2 className="w-4 h-4 text-accent animate-spin" />
            Checking your sources against official databases…
          </div>
          <ol className="space-y-2 pl-5 border-l border-line ml-1.5">
            {agentSteps.map((step) => (
              <li key={step.id} className="text-xs">
                <span className="font-medium text-ink">{step.title}</span>
                {step.duration_ms > 0 && (
                  <span className="text-faint ml-1.5">{(step.duration_ms / 1000).toFixed(1)}s</span>
                )}
                <p className="text-muted mt-0.5">{step.detail}</p>
              </li>
            ))}
          </ol>
        </div>
      )}

      {analysis && (
        <>
          {/* 1. VERDICT HERO CARD (Its one job: what's happening + 3 matching proof chips) */}
          <section className={`rounded-xl border p-6 space-y-4 ${heroTheme.card}`}>
            <p className={`text-xs font-semibold ${heroTheme.eyebrow}`}>{heroTheme.eyebrowText}</p>

            <h1 className="font-serif text-[clamp(1.65rem,2.6vw,2.15rem)] font-bold leading-[1.16] text-ink tracking-tight">
              {redactText(translation?.hero_headline || analysis.hero_headline || analysis.domain_label, redactPII)}
            </h1>

            <p className="text-[15px] text-[#3F3D39] leading-relaxed max-w-[60ch]">
              {redactText(translation?.bottom_line || analysis.bottom_line || '', redactPII)}
            </p>

            <div className="no-print flex flex-wrap items-center gap-2.5 pt-1">
              {analysis.urgency === 'urgent' && analysis.emergency_contacts?.[0]?.number && (() => {
                const topCall = analysis.emergency_contacts[0]
                const num = topCall.number
                const cleanDigits = num.replace(/[^0-9+]/g, '')
                if (!cleanDigits) return null
                const label = `Call ${num} (${topCall.label.split('(')[0].trim()})`
                return (
                  <a
                    href={`tel:${cleanDigits}`}
                    className="inline-flex items-center gap-2 px-4 py-2.5 rounded-lg bg-[#B42318] hover:bg-[#991B1B] text-white text-sm font-semibold transition-colors"
                  >
                    <Phone className="w-4 h-4" /> {label}
                  </a>
                )
              })()}
              <button
                onClick={handleCopyER}
                className="inline-flex items-center gap-1.5 px-3.5 py-2.5 rounded-lg bg-surface hover:bg-subtle border border-line text-sm font-medium text-ink transition-colors"
              >
                {copiedER ? <Check className="w-4 h-4 text-accent" /> : <Copy className="w-4 h-4 text-muted" />}
                {copiedER
                  ? 'Copied'
                  : analysis.domain === 'medical'
                  ? analysis.urgency === 'urgent'
                    ? 'Copy for ER'
                    : 'Copy summary'
                  : 'Copy brief'}
              </button>
              <button
                onClick={handleShareWhatsApp}
                className="inline-flex items-center gap-1.5 px-3.5 py-2.5 rounded-lg bg-surface hover:bg-subtle border border-line text-sm font-medium text-ink transition-colors"
              >
                <MessageCircle className="w-4 h-4 text-[#0F5C4D]" />
                WhatsApp
              </button>
            </div>

            {heroEvidenceClaims.length > 0 && (
              <div className="no-print flex flex-wrap gap-2 pt-1">
                {heroEvidenceClaims.map((claim) => {
                  const isOpen = activePillId === claim.id
                  const primaryProof = claim.external_proofs[0]
                  const showVal =
                    claim.value && !claim.label.toLowerCase().includes(claim.value.toLowerCase())
                  const pillText = `${claim.label}${showVal ? ` ${claim.value}` : ''}`
                  return (
                    <div key={claim.id} className="relative">
                      <button
                        onClick={() => setActivePillId(isOpen ? null : claim.id)}
                        className={`px-3 py-1.5 rounded-lg bg-surface text-xs font-medium text-ink border transition-all ${
                          isOpen
                            ? 'border-ink ring-1 ring-ink'
                            : 'border-[#E6DFD7] hover:border-[#C7BEB3]'
                        }`}
                      >
                        {pillText.length > 34 ? `${pillText.slice(0, 33).trim()}…` : pillText}
                      </button>

                      {isOpen && (
                        <div className="fixed inset-x-4 bottom-4 sm:inset-auto sm:absolute sm:left-0 sm:top-10 z-40 sm:w-[330px] rounded-xl bg-[#191816] text-white p-4 shadow-2xl space-y-2.5">
                          <div className="flex items-center justify-between text-[11px] text-[#A8A29E]">
                            <span>From {sourceLabel(claim.source_id)}</span>
                            <button
                              onClick={() => setActivePillId(null)}
                              aria-label="Close proof"
                              className="text-[#A8A29E] hover:text-white"
                            >
                              <X className="w-3.5 h-3.5" />
                            </button>
                          </div>

                          <p className="text-[13px] leading-relaxed text-[#F5F5F4]">
                            <span className="bg-[#FDE68A] text-[#191816] px-1 py-0.5 rounded-sm font-medium">
                              {claim.source_quote || `${claim.label}: ${claim.value}`}
                            </span>
                          </p>

                          {primaryProof && (
                            <p className="text-xs leading-relaxed text-[#D6D3D1] pt-2 border-t border-white/15">
                              {primaryProof.snippet}
                            </p>
                          )}

                          <div className="flex items-center justify-between pt-1">
                            <button
                              onClick={() => {
                                onJumpToSource({
                                  sourceId: claim.source_id,
                                  quote: claim.source_quote,
                                  bbox: claim.bbox,
                                  claimLabel: claim.label,
                                })
                                setActivePillId(null)
                              }}
                              className="text-xs font-semibold text-[#FCD34D] hover:underline"
                            >
                              Show in source
                            </button>
                            {safeHttpUrl(primaryProof?.url) && (
                              <a
                                href={safeHttpUrl(primaryProof?.url)}
                                target="_blank"
                                rel="noopener noreferrer"
                                className="inline-flex items-center gap-1 text-[11px] text-[#A8A29E] hover:text-white"
                              >
                                {primaryProof?.authority} <ExternalLink className="w-2.5 h-2.5" />
                              </a>
                            )}
                          </div>
                        </div>
                      )}
                    </div>
                  )
                })}
              </div>
            )}
          </section>

          {/* 2. PROMINENT VERIFICATION STRIP (Up front, right under the verdict!) */}
          <div className="no-print rounded-xl border border-line bg-surface px-4 py-3 space-y-2.5">
            <button
              onClick={() => setShowSteps((v) => !v)}
              className="w-full flex items-center justify-between gap-3 text-left"
            >
              <span className="flex items-center gap-2 text-xs text-ink min-w-0">
                <ShieldCheck className="w-4 h-4 text-accent shrink-0" />
                <span className="truncate">
                  <strong className="font-semibold">Verified against:</strong>{' '}
                  <span className="text-muted">
                    {analysis.verification_summary} · {totalSec}s · Nothing stored
                  </span>
                </span>
              </span>
              <span className="inline-flex items-center gap-1 text-xs font-medium text-accent shrink-0">
                {showSteps ? 'Hide steps' : 'How it checked'}
                {showSteps ? <ChevronDown className="w-3.5 h-3.5" /> : <ChevronRight className="w-3.5 h-3.5" />}
              </span>
            </button>

            {showSteps && (
              <div className="pt-2.5 border-t border-line space-y-3 text-xs">
                <ol className="space-y-2">
                  {agentSteps.map((s) => (
                    <li key={s.id} className="flex items-baseline justify-between gap-3">
                      <div>
                        <span className="font-medium text-ink">{s.title}</span>
                        <p className="text-muted mt-0.5">{s.detail}</p>
                      </div>
                      <span className="font-mono text-[11px] text-faint shrink-0">
                        {(s.duration_ms / 1000).toFixed(1)}s
                      </span>
                    </li>
                  ))}
                </ol>

                {meds.some((m) => m.external_proofs.length > 0) && (
                  <div className="pt-2.5 border-t border-line space-y-1.5">
                    <p className="text-[11px] font-semibold text-ink">Official database records checked</p>
                    <div className="divide-y divide-line">
                      {meds
                        .filter((m) => m.external_proofs.length > 0)
                        .map((m) => {
                          const rx = m.external_proofs.find((p) => p.authority.includes('NIH'))
                          const fda = m.external_proofs.find((p) => p.authority.includes('FDA'))
                          return (
                            <div key={m.id} className="py-1.5 flex flex-wrap items-center justify-between gap-2">
                              <button
                                onClick={() =>
                                  onJumpToSource({
                                    sourceId: m.source_id,
                                    quote: m.source_quote,
                                    bbox: m.bbox,
                                    claimLabel: m.label,
                                  })
                                }
                                className="text-left hover:underline"
                              >
                                <span className="font-medium text-ink">{m.label}</span>
                                {m.normalized_name &&
                                  m.normalized_name.toLowerCase() !== m.label.toLowerCase() && (
                                    <span className="text-muted"> ({m.normalized_name})</span>
                                  )}
                                <span className="text-faint"> · {sourceLabel(m.source_id)}</span>
                              </button>
                              <div className="flex items-center gap-2.5">
                                {safeHttpUrl(rx?.url) && (
                                  <a
                                    href={safeHttpUrl(rx?.url)}
                                    target="_blank"
                                    rel="noopener noreferrer"
                                    className="inline-flex items-center gap-0.5 text-accent hover:underline font-medium"
                                  >
                                    NIH Drug Check <ExternalLink className="w-2.5 h-2.5" />
                                  </a>
                                )}
                                {safeHttpUrl(fda?.url) && (
                                  <a
                                    href={safeHttpUrl(fda?.url)}
                                    target="_blank"
                                    rel="noopener noreferrer"
                                    className="inline-flex items-center gap-0.5 text-accent hover:underline font-medium"
                                  >
                                    FDA Label <ExternalLink className="w-2.5 h-2.5" />
                                  </a>
                                )}
                              </div>
                            </div>
                          )
                        })}
                    </div>
                  </div>
                )}
              </div>
            )}
          </div>

          {/* 3. NEEDS YOUR INPUT (Compact single grouped card if 3+ items; individual cards if 1-2) */}
          {pendingClaims.length > 0 && (
            <div className="no-print space-y-2.5">
              {pendingClaims.length >= 3 ? (
                <div className="bg-[#FDF5DF] border border-[#EDD59C] rounded-xl px-5 py-4 space-y-3">
                  <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2">
                    <div className="space-y-0.5">
                      <p className="text-[11px] font-semibold text-[#8A5300]">
                        Missing details · {pendingClaims.length} items need confirmation
                      </p>
                      <p className="text-sm font-semibold text-ink">
                        Exact doses were not listed for {pendingClaims.length} items. We will not guess — click any item to enter it, or confirm with your doctor.
                      </p>
                    </div>
                  </div>
                  <div className="flex flex-wrap gap-1.5">
                    {pendingClaims.map((claim) => (
                      <button
                        key={claim.id}
                        onClick={() => {
                          setEditingClaimId(editingClaimId === claim.id ? null : claim.id)
                          setEditValue('')
                        }}
                        className={`px-2.5 py-1 rounded-lg border text-xs font-medium transition-colors ${
                          editingClaimId === claim.id
                            ? 'bg-[#1A1917] text-white border-[#1A1917]'
                            : 'bg-surface border-[#E2CFA0] text-ink hover:bg-subtle'
                        }`}
                      >
                        {claim.label}
                      </button>
                    ))}
                  </div>
                  {editingClaimId && (() => {
                    const target = pendingClaims.find((c) => c.id === editingClaimId)
                    if (!target) return null
                    return (
                      <div className="flex flex-wrap items-center gap-2 pt-1 border-t border-[#EDD59C]">
                        <span className="text-xs font-semibold text-ink">{target.label}:</span>
                        <input
                          value={editValue}
                          onChange={(e) => setEditValue(e.target.value)}
                          placeholder={
                            analysis.domain === 'medical' ? 'Exact dose (e.g. 40 mg)' : 'Enter confirmed detail'
                          }
                          className="w-44 bg-surface border border-[#D8BE7A] rounded-lg px-2.5 py-1.5 text-xs text-ink focus:outline-none focus:border-ink"
                        />
                        <button
                          disabled={confirmingId === target.id}
                          onClick={() => handleConfirm(target, 'edit', editValue)}
                          className="px-3 py-1.5 rounded-lg bg-[#1A1917] text-white text-xs font-medium"
                        >
                          Save
                        </button>
                        <button
                          disabled={confirmingId === target.id}
                          onClick={() => handleConfirm(target, 'hold')}
                          className="px-3 py-1.5 rounded-lg bg-surface border border-[#E2CFA0] text-ink text-xs font-medium"
                        >
                          {analysis.domain === 'medical' ? 'Ask the doctor' : 'Mark unverified'}
                        </button>
                      </div>
                    )
                  })()}
                </div>
              ) : (
                pendingClaims.map((claim) => (
                  <div
                    key={claim.id}
                    className="bg-[#FDF5DF] border border-[#EDD59C] rounded-xl px-5 py-4 flex flex-col sm:flex-row sm:items-center justify-between gap-3"
                  >
                    <div className="space-y-0.5 min-w-0">
                      <p className="text-[11px] font-semibold text-[#8A5300]">
                        {claim.clarity === 'ambiguous'
                          ? 'Could not read · Needs your input'
                          : 'Missing detail · Needs your input'}
                      </p>
                      <p className="text-sm font-bold text-ink">
                        {claim.label}{' '}
                        <span className="font-normal text-[#5C491F]">
                          — the note says “{claim.value || claim.source_quote}”. We will not guess.
                        </span>
                      </p>
                    </div>

                    {editingClaimId === claim.id ? (
                      <div className="flex gap-1.5 shrink-0">
                        <input
                          value={editValue}
                          onChange={(e) => setEditValue(e.target.value)}
                          placeholder={
                            analysis.domain === 'medical' ? 'Exact dose (e.g. 40 mg)' : 'Enter confirmed detail'
                          }
                          className="w-40 bg-surface border border-[#D8BE7A] rounded-lg px-2.5 py-1.5 text-xs text-ink focus:outline-none focus:border-ink"
                        />
                        <button
                          disabled={confirmingId === claim.id}
                          onClick={() => handleConfirm(claim, 'edit', editValue)}
                          className="px-3 py-1.5 rounded-lg bg-[#1A1917] text-white text-xs font-medium"
                        >
                          Save
                        </button>
                      </div>
                    ) : (
                      <div className="flex gap-2 shrink-0">
                        <button
                          disabled={confirmingId === claim.id}
                          onClick={() => handleConfirm(claim, 'hold')}
                          className="px-3 py-1.5 rounded-lg bg-[#1A1917] hover:opacity-90 text-white text-xs font-medium"
                        >
                          {analysis.domain === 'medical' ? 'Ask the doctor' : 'Mark unverified'}
                        </button>
                        <button
                          disabled={confirmingId === claim.id}
                          onClick={() => {
                            setEditingClaimId(claim.id)
                            setEditValue('')
                          }}
                          className="px-3 py-1.5 rounded-lg bg-surface hover:bg-subtle border border-[#E2CFA0] text-ink text-xs font-medium"
                        >
                          {analysis.domain === 'medical' ? 'I know the dose' : 'I can confirm'}
                        </button>
                      </div>
                    )}
                  </div>
                ))
              )}
            </div>
          )}

          {/* 4. TWO-COLUMN CORE: "What to do" (left) + "For the doctor" (right) */}
          <section className="grid grid-cols-1 md:grid-cols-2 gap-4">
            {/* Left Card: ONE unified, deduped Action Checklist */}
            <div className="bg-surface border border-line rounded-xl p-5 flex flex-col justify-between space-y-4">
              <div className="space-y-3">
                <div className="flex items-center justify-between gap-2">
                  <h2 className="font-serif text-[18px] font-bold text-ink">What to do</h2>
                  {(meds.length > 0 || analysis.urgency !== 'urgent') && (
                    <button
                      onClick={onDownloadICS}
                      className="no-print inline-flex items-center gap-1 text-xs font-medium text-accent hover:underline"
                    >
                      <Calendar className="w-3.5 h-3.5" /> .ics reminders
                    </button>
                  )}
                </div>

                <div className="divide-y divide-line">
                  {orderedActions.map((item) => {
                    const done = !!checkedItems[item.id]
                    const tItem = translation?.checklist?.[item.id] || null
                    const txt = tItem?.text || item.text
                    const rat = tItem?.rationale || item.rationale
                    const isHold = item.priority === 'do_not_do'
                    const proofs = getProofsForAction(item.claim_ids)
                    const linkedClaims = item.claim_ids
                      .map((id) => claimsById.get(id))
                      .filter((c): c is ExtractedClaim => !!c)
                    const firstClaim =
                      linkedClaims.find((c) => c.bbox && c.bbox.length === 4) || linkedClaims[0]
                    const proofOpen = expandedProofId === item.id

                    return (
                      <div key={item.id} className="py-3 space-y-1.5">
                        <div className="flex items-start justify-between gap-2">
                          <label className="flex items-start gap-2.5 cursor-pointer flex-1 min-w-0">
                            <input
                              type="checkbox"
                              checked={done}
                              onChange={() => setCheckedItems((p) => ({ ...p, [item.id]: !p[item.id] }))}
                              className="mt-1 accent-[#1A1917] w-3.5 h-3.5 shrink-0"
                            />
                            <div className="min-w-0 space-y-0.5">
                              <p
                                className={`text-[13px] font-semibold leading-snug ${
                                  done ? 'line-through text-faint' : isHold ? 'text-[#B42318]' : 'text-ink'
                                }`}
                              >
                                {redactText(txt, redactPII)}
                              </p>
                              {rat && (
                                <p className="text-xs text-muted leading-relaxed">
                                  {redactText(rat, redactPII)}
                                </p>
                              )}
                            </div>
                          </label>

                          {proofs.length > 0 && (
                            <button
                              onClick={() => setExpandedProofId(proofOpen ? null : item.id)}
                              className="no-print shrink-0 text-[11px] font-medium text-muted hover:text-ink underline mt-0.5"
                            >
                              {proofOpen ? 'Hide' : 'Proof'}
                            </button>
                          )}
                        </div>

                        {proofOpen && (
                          <div className="no-print ml-6 p-3 rounded-lg bg-canvas border border-line space-y-2 text-[11px]">
                            <div className="flex flex-wrap items-center gap-2">
                              {(() => {
                                const targetClaim =
                                  linkedClaims.find((c) => c.bbox && c.bbox.length === 4) || firstClaim
                                const sid = targetClaim?.source_id || item.source_ids[0]
                                if (!sid) return null
                                return (
                                  <button
                                    key={sid}
                                    onClick={() =>
                                      onJumpToSource({
                                        sourceId: sid,
                                        quote: targetClaim?.source_quote,
                                        bbox: targetClaim?.bbox,
                                        claimLabel: targetClaim?.label,
                                      })
                                    }
                                    className="px-2 py-0.5 rounded bg-surface border border-line text-ink font-medium hover:bg-subtle"
                                  >
                                    Show in {sourceLabel(sid)}
                                  </button>
                                )
                              })()}
                              {proofs
                                .filter((p) => !!safeHttpUrl(p.url))
                                .filter((p, i, arr) => arr.findIndex((x) => x.url === p.url) === i)
                                .slice(0, 3)
                                .map((p, i) => (
                                  <a
                                    key={i}
                                    href={safeHttpUrl(p.url)}
                                    target="_blank"
                                    rel="noopener noreferrer"
                                    className="inline-flex items-center gap-0.5 px-2 py-0.5 rounded bg-accent-soft text-accent hover:underline font-medium"
                                  >
                                    {p.authority}
                                    <ExternalLink className="w-2.5 h-2.5" />
                                  </a>
                                ))}
                            </div>
                            {proofs.slice(0, 3).map((p, i) => (
                              <p key={i} className="text-muted leading-relaxed">
                                <span className="font-semibold text-ink">{p.authority}:</span> {p.snippet}
                              </p>
                            ))}
                          </div>
                        )}
                      </div>
                    )
                  })}
                </div>
              </div>
            </div>

            {/* Right Card: For the doctor (Labs + Med count + Full Handoff Form) */}
            <div className="bg-surface border border-line rounded-xl p-5 flex flex-col justify-between space-y-4">
              <div className="space-y-3">
                <h2 className="font-serif text-[18px] font-bold text-ink">
                  {analysis.domain === 'medical' ? 'For the doctor' : 'Key details to share'}
                </h2>

                <div className="divide-y divide-line text-[13px]">
                  {labs.length > 0 && (
                    <>
                      {labs.map((l) => {
                        const flagged = l.verification_status === 'conflict' || l.external_proofs.some((p) => p.status === 'warning' || p.status === 'conflict')
                        return (
                          <button
                            key={l.id}
                            onClick={() =>
                              onJumpToSource({
                                sourceId: l.source_id,
                                quote: l.source_quote,
                                bbox: l.bbox,
                                claimLabel: l.label,
                              })
                            }
                            className="w-full py-2 text-left hover:bg-subtle/60 rounded transition-colors"
                          >
                            <div className="flex items-baseline justify-between gap-2">
                              <span className="text-muted">{l.label}</span>
                              <span className={`font-semibold text-right ${flagged ? 'text-[#B42318]' : 'text-ink'}`}>
                                {l.value}
                              </span>
                            </div>
                            {l.external_proofs[0] && (
                              <p className="text-[11px] text-faint mt-0.5 leading-snug">
                                {l.external_proofs[0].snippet}
                              </p>
                            )}
                          </button>
                        )
                      })}
                    </>
                  )}

                  {meds.length > 0 && (
                    <>
                      <div className="py-2 flex items-baseline justify-between gap-2">
                        <span className="text-muted">Medicines</span>
                        <span className="font-semibold text-ink">{meds.length} listed</span>
                      </div>
                      {(() => {
                        const safeTimed = meds.filter(
                          (m) => m.verification_status === 'verified' && m.timing
                        )
                        if (safeTimed.length === 0) return null
                        const slots = ['morning', 'afternoon', 'evening', 'night'] as const
                        return (
                          <div className="py-2.5 space-y-1.5">
                            <p className="text-xs text-muted">Safe daily timing (verified only)</p>
                            {slots.map((slot) => {
                              const items = safeTimed.filter((m) => m.timing === slot)
                              if (items.length === 0) return null
                              return (
                                <div key={slot} className="flex items-baseline justify-between gap-2 text-xs">
                                  <span className="capitalize text-muted">{slot}</span>
                                  <span className="font-medium text-ink text-right">
                                    {items.map((i) => i.label).join(', ')}
                                  </span>
                                </div>
                              )
                            })}
                          </div>
                        )
                      })()}
                    </>
                  )}

                  {analysis.live_environment?.found && (
                        <div className="py-2 space-y-2">
                          <div className="flex items-center justify-between text-xs gap-2">
                            <span className="text-muted">
                              {analysis.live_environment.weather?.temperature_c != null
                                ? 'Live weather & air'
                                : 'Location map'}
                            </span>
                            <div className="flex items-center gap-2.5">
                              {safeHttpUrl(analysis.live_environment.weather?.source_url) && (
                                <a
                                  href={safeHttpUrl(analysis.live_environment.weather?.source_url)}
                                  target="_blank"
                                  rel="noopener noreferrer"
                                  className="inline-flex items-center gap-0.5 text-accent hover:underline font-medium"
                                >
                                  Open-Meteo proof <ExternalLink className="w-2.5 h-2.5" />
                                </a>
                              )}
                              {safeHttpUrl(analysis.live_environment.traffic_url) && (
                                <a
                                  href={safeHttpUrl(analysis.live_environment.traffic_url)}
                                  target="_blank"
                                  rel="noopener noreferrer"
                                  className="inline-flex items-center gap-0.5 text-accent hover:underline font-medium"
                                >
                                  Traffic map <ExternalLink className="w-2.5 h-2.5" />
                                </a>
                              )}
                            </div>
                          </div>
                          {analysis.live_environment.weather?.temperature_c != null && (
                            <p className="text-xs font-semibold text-ink">
                              {analysis.live_environment.weather?.temperature_c ?? '—'}°C · Rain{' '}
                              {analysis.live_environment.weather?.rain_mm ?? '—'} mm · Wind{' '}
                              {analysis.live_environment.weather?.wind_kmh ?? '—'} km/h · AQI{' '}
                              {analysis.live_environment.aqi?.us_aqi ?? '—'}
                            </p>
                          )}

                          {/* Embedded Interactive OpenStreetMap Widget */}
                          {analysis.live_environment.lat && analysis.live_environment.lon && (() => {
                            const lat = mapFocus?.lat ?? Number(analysis.live_environment.lat)
                            const lon = mapFocus?.lon ?? Number(analysis.live_environment.lon)
                            const d = 0.035
                            const bbox = `${(lon - d).toFixed(4)},${(lat - d).toFixed(4)},${(lon + d).toFixed(4)},${(lat + d).toFixed(4)}`
                            const embedUrl = `https://www.openstreetmap.org/export/embed.html?bbox=${bbox}&layer=mapnik&marker=${lat.toFixed(5)},${lon.toFixed(5)}`
                            return (
                              <div className="no-print space-y-1">
                                <div className="rounded-lg overflow-hidden border border-line bg-canvas">
                                  <iframe
                                    title="Verified Location Map"
                                    src={embedUrl}
                                    referrerPolicy="no-referrer"
                                    className="w-full h-44 border-0"
                                    loading="lazy"
                                  />
                                </div>
                                <div className="flex items-center justify-between text-[11px] text-faint">
                                  <span className="truncate">
                                    Pin: {mapFocus ? mapFocus.label : String(analysis.live_environment.location_name).split(',')[0]}
                                  </span>
                                  {mapFocus && (
                                    <button
                                      onClick={() => setMapFocus(null)}
                                      className="text-accent hover:underline shrink-0 ml-2"
                                    >
                                      Reset pin
                                    </button>
                                  )}
                                </div>
                              </div>
                            )
                          })()}
                        </div>
                      )}

                      {analysis.emergency_contacts && analysis.emergency_contacts.length > 0 && (
                        <div className="py-2 space-y-1.5">
                          <p className="text-xs text-muted">Who to call right now</p>
                          <div className="space-y-1.5">
                            {analysis.emergency_contacts.map((ec, idx) => (
                              <a
                                key={idx}
                                href={`tel:${ec.number.replace(/[^0-9+]/g, '')}`}
                                className="flex items-center justify-between gap-2 px-3 py-2 rounded-lg bg-canvas border border-line hover:border-ink transition-colors"
                              >
                                <div className="min-w-0">
                                  <p className="text-xs font-semibold text-ink truncate">{ec.label}</p>
                                  {ec.note && <p className="text-[11px] text-muted truncate">{ec.note}</p>}
                                </div>
                                <span className="inline-flex items-center gap-1 text-xs font-bold text-[#B42318] shrink-0">
                                  <Phone className="w-3 h-3" /> {ec.number}
                                </span>
                              </a>
                            ))}
                          </div>
                        </div>
                      )}

                      {analysis.nearby_facilities.length > 0 && (
                        <div className="py-2 space-y-1">
                          <p className="text-xs text-muted">Nearest verified help (click to pin on map)</p>
                          {analysis.nearby_facilities.slice(0, 4).map((fac, idx) => (
                            <div
                              key={idx}
                              className="flex items-center justify-between gap-2 text-xs py-0.5"
                            >
                              <button
                                onClick={() => setMapFocus({ lat: fac.lat, lon: fac.lon, label: fac.name })}
                                className="font-medium text-ink hover:text-accent text-left truncate"
                              >
                                {fac.name}
                              </button>
                              {safeHttpUrl(fac.maps_url) && (
                                <a
                                  href={safeHttpUrl(fac.maps_url)}
                                  target="_blank"
                                  rel="noopener noreferrer"
                                  className="text-muted hover:text-accent shrink-0"
                                >
                                  {fac.distance_km} km · Route ↗
                                </a>
                              )}
                            </div>
                          ))}
                        </div>
                      )}

                      {Array.isArray(analysis.live_environment?.news_headlines) &&
                        analysis.live_environment.news_headlines.length > 0 && (
                          <div className="py-2 space-y-1">
                            <p className="text-xs text-muted">Live news check</p>
                            {analysis.live_environment.news_headlines.slice(0, 2).map((n: any, idx: number) => {
                              const href = safeHttpUrl(n.url)
                              if (!href) return null
                              return (
                                <a
                                  key={idx}
                                  href={href}
                                  target="_blank"
                                  rel="noopener noreferrer"
                                  className="block text-xs text-accent hover:underline leading-snug"
                                >
                                  {n.title} ↗
                                </a>
                              )
                            })}
                          </div>
                        )}
                </div>
              </div>

              <div className="no-print flex gap-2">
                <button
                  onClick={() => onSetOpenDrawer(openDrawer === 'doctor' ? null : 'doctor')}
                  className="flex-1 py-2 rounded-lg border border-line bg-surface hover:bg-subtle text-xs font-medium text-ink transition-colors"
                >
                  {openDrawer === 'doctor'
                    ? 'Close form'
                    : analysis.domain === 'medical'
                    ? 'Hospital intake form'
                    : 'Incident report form'}
                </button>
                <button
                  onClick={handleDownloadJSON}
                  className="px-3 py-2 rounded-lg border border-line bg-surface hover:bg-subtle text-xs font-medium text-muted hover:text-ink transition-colors"
                >
                  JSON
                </button>
              </div>
            </div>
          </section>

          {/* 5. DEEP-DIVE REFERENCE PILLS (Clean, non-duplicate details on demand) */}
          <div className="no-print flex flex-wrap gap-2">
            {(
              [
                { id: 'medicines', label: `Medicines (${meds.length})`, show: meds.length > 0 },
                { id: 'labs', label: `Labs (${labs.length})`, show: labs.length > 0 },
                { id: 'alerts', label: `All alerts (${analysis.alerts.length})`, show: analysis.alerts.length > 0 },
              ] as const
            )
              .filter((p) => p.show)
              .map((pill) => {
                const active = openDrawer === pill.id
                return (
                  <button
                    key={pill.id}
                    onClick={() => onSetOpenDrawer(active ? null : pill.id)}
                    className={`px-3.5 py-1.5 rounded-lg border text-xs font-medium transition-colors ${
                      active
                        ? 'bg-ink text-white border-ink'
                        : 'bg-surface text-ink border-line hover:bg-subtle'
                    }`}
                  >
                    {pill.label}
                  </button>
                )
              })}
          </div>

          {/* Expandable Reference Drawer */}
          {openDrawer && (
            <div className="bg-surface border border-line rounded-xl p-5 space-y-3">
              <div className="flex items-center justify-between">
                <h3 className="font-serif text-base font-bold text-ink">
                  {openDrawer === 'medicines'
                    ? `Verified medicines (${meds.length})`
                    : openDrawer === 'labs'
                    ? `Checked lab values (${labs.length})`
                    : openDrawer === 'alerts'
                    ? `All verified alerts (${analysis.alerts.length})`
                    : analysis.form_title}
                </h3>
                <button
                  onClick={() => onSetOpenDrawer(null)}
                  className="text-muted hover:text-ink"
                  aria-label="Close panel"
                >
                  <X className="w-4 h-4" />
                </button>
              </div>

              {openDrawer === 'medicines' && (
                <div className="divide-y divide-line text-xs">
                  {meds.map((m) => (
                    <div key={m.id} className="py-2.5 space-y-1">
                      <div className="flex items-baseline justify-between gap-2">
                        <span className="font-semibold text-ink">
                          {m.label}
                          {m.normalized_name &&
                            m.normalized_name.toLowerCase() !== m.label.toLowerCase() && (
                              <span className="font-normal text-muted"> ({m.normalized_name})</span>
                            )}
                          <span className="font-normal text-muted"> · {m.value}</span>
                        </span>
                        <button
                          onClick={() =>
                            onJumpToSource({
                              sourceId: m.source_id,
                              quote: m.source_quote,
                              bbox: m.bbox,
                              claimLabel: m.label,
                            })
                          }
                          className="text-accent hover:underline shrink-0"
                        >
                          {m.source_id}
                        </button>
                      </div>
                      {m.external_proofs.map((p, idx) => (
                        <p key={idx} className="text-muted">
                          <span className="font-medium text-ink">{p.authority}:</span> {p.snippet}{' '}
                          {safeHttpUrl(p.url) && (
                            <a href={safeHttpUrl(p.url)} target="_blank" rel="noopener noreferrer" className="text-accent hover:underline">
                              Open ↗
                            </a>
                          )}
                        </p>
                      ))}
                    </div>
                  ))}
                </div>
              )}

              {openDrawer === 'labs' && (
                <div className="divide-y divide-line text-xs">
                  {labs.map((l) => (
                    <div key={l.id} className="py-2.5 space-y-1">
                      <div className="flex items-baseline justify-between">
                        <span className="font-semibold text-ink">
                          {l.label}: {l.value}
                        </span>
                        <span className={l.verification_status === 'conflict' ? 'text-[#B42318] font-medium' : 'text-accent'}>
                          {l.verification_status}
                        </span>
                      </div>
                      {l.external_proofs[0] && <p className="text-muted">{l.external_proofs[0].snippet}</p>}
                    </div>
                  ))}
                </div>
              )}

              {openDrawer === 'alerts' && (
                <div className="divide-y divide-line text-xs">
                  {analysis.alerts.map((al) => (
                    <div key={al.id} className="py-2.5 space-y-1">
                      <p className={`font-semibold ${al.severity === 'critical' ? 'text-[#B42318]' : 'text-[#8A5300]'}`}>
                        {al.title}
                      </p>
                      <p className="text-muted leading-relaxed">{redactText(al.explanation, redactPII)}</p>
                      {safeHttpUrl(al.proofs[0]?.url) && (
                        <a
                          href={safeHttpUrl(al.proofs[0]?.url)}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="inline-flex items-center gap-1 text-accent hover:underline"
                        >
                          {al.proofs[0].authority} <ExternalLink className="w-2.5 h-2.5" />
                        </a>
                      )}
                    </div>
                  ))}
                </div>
              )}

              {openDrawer === 'doctor' && (
                <div className="space-y-4">
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                    {analysis.form_fields.map((f) => (
                      <div key={f.key} className="space-y-1">
                        <label className="text-[11px] font-medium text-muted">{f.label}</label>
                        <input
                          value={redactText(editedForm[f.key] ?? f.value, redactPII)}
                          onChange={(e) => setEditedForm((p) => ({ ...p, [f.key]: e.target.value }))}
                          className="w-full rounded-lg border border-line px-2.5 py-1.5 text-xs text-ink focus:outline-none focus:border-ink"
                        />
                      </div>
                    ))}
                  </div>
                  <div className="flex gap-2">
                    <button
                      onClick={() => window.print()}
                      className="px-3 py-1.5 rounded-lg bg-[#1A1917] text-white text-xs font-medium"
                    >
                      Print PDF
                    </button>
                    <button
                      onClick={handleDownloadJSON}
                      className="px-3 py-1.5 rounded-lg border border-line text-xs font-medium text-ink hover:bg-subtle"
                    >
                      Download JSON
                    </button>
                  </div>
                </div>
              )}
            </div>
          )}

          {/* 6. GROUNDED Q&A BAR */}
          {qaHistory.length > 0 && (
            <div className="space-y-3">
              {qaHistory.map((item, idx) => (
                <div key={idx} className="bg-surface border border-line rounded-xl p-4 space-y-1 text-sm">
                  <p className="font-semibold text-ink">{item.q}</p>
                  <p className="text-muted leading-relaxed">{item.answer}</p>
                </div>
              ))}
            </div>
          )}

          <form
            onSubmit={handleSendQA}
            className="no-print bg-surface border border-line rounded-xl px-4 py-2 flex items-center gap-3"
          >
            <input
              value={qaInput}
              onChange={(e) => setQaInput(e.target.value)}
              disabled={qaLoading}
              placeholder="Ask about this note only"
              className="flex-1 bg-transparent text-sm text-ink placeholder:text-faint focus:outline-none"
            />
            <span className="text-xs text-faint shrink-0">
              {sources.length} {sources.length === 1 ? 'source' : 'sources'}
            </span>
            <button
              type="submit"
              disabled={qaLoading || !qaInput.trim()}
              aria-label="Send"
              className="w-8 h-8 rounded-lg bg-[#1A1917] hover:opacity-90 disabled:opacity-35 text-white flex items-center justify-center transition-opacity"
            >
              {qaLoading ? <Loader2 className="w-4 h-4 animate-spin" /> : <Send className="w-3.5 h-3.5" />}
            </button>
          </form>
        </>
      )}
    </div>
  )
}
