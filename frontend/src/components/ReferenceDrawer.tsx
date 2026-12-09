import React from 'react'
import { ExternalLink, X } from 'lucide-react'
import type { AnalysisResult, ExtractedClaim, HighlightFocus } from '../types'
import { redactText, safeHttpUrl } from '../utils/safety'
import type { BottomDrawer } from './WorkspaceView'

interface ReferenceDrawerProps {
  openDrawer: Exclude<BottomDrawer, null>
  analysis: AnalysisResult
  meds: ExtractedClaim[]
  labs: ExtractedClaim[]
  redactPII: boolean
  editedForm: Record<string, string>
  onEditFormField: (key: string, value: string) => void
  onClose: () => void
  onJumpToSource: (focus: HighlightFocus) => void
  onDownloadJSON: () => void
}

export const ReferenceDrawer: React.FC<ReferenceDrawerProps> = React.memo(
  ({
    openDrawer,
    analysis,
    meds,
    labs,
    redactPII,
    editedForm,
    onEditFormField,
    onClose,
    onJumpToSource,
    onDownloadJSON,
  }) => {
    const title =
      openDrawer === 'medicines'
        ? `Verified medicines (${meds.length})`
        : openDrawer === 'labs'
        ? `Checked lab values (${labs.length})`
        : openDrawer === 'alerts'
        ? `All verified alerts (${analysis.alerts.length})`
        : analysis.form_title

    return (
      <div className="bg-surface border border-line rounded-xl p-5 space-y-3">
        <div className="flex items-center justify-between">
          <h3 className="font-serif text-base font-bold text-ink">{title}</h3>
          <button onClick={onClose} className="text-muted hover:text-ink" aria-label="Close panel">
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
                      <a
                        href={safeHttpUrl(p.url)}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="text-accent hover:underline"
                      >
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
                  <span
                    className={
                      l.verification_status === 'conflict' ? 'text-[#B42318] font-medium' : 'text-accent'
                    }
                  >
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
                <p
                  className={`font-semibold ${
                    al.severity === 'critical' ? 'text-[#B42318]' : 'text-[#8A5300]'
                  }`}
                >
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
                    onChange={(e) => onEditFormField(f.key, e.target.value)}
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
                onClick={onDownloadJSON}
                className="px-3 py-1.5 rounded-lg border border-line text-xs font-medium text-ink hover:bg-subtle"
              >
                Download JSON
              </button>
            </div>
          </div>
        )}
      </div>
    )
  }
)
ReferenceDrawer.displayName = 'ReferenceDrawer'
