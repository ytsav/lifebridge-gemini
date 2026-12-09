import React, { useRef } from 'react'
import type { AnalysisResult, HighlightFocus, SourceItem } from '../types'

interface SourceRailProps {
  sources: SourceItem[]
  analysis: AnalysisResult | null
  selectedSourceId: string | null
  onSelectSource: (id: string) => void
  onAddSource: (src: Omit<SourceItem, 'id'>) => void
  highlight: HighlightFocus | null
  onClearHighlight: () => void
}

function escapeRegExp(s: string) {
  return s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

export const SourceRail: React.FC<SourceRailProps> = ({
  sources,
  analysis,
  selectedSourceId,
  onSelectSource,
  onAddSource,
  highlight,
  onClearHighlight,
}) => {
  const fileInputRef = useRef<HTMLInputElement>(null)
  const activeSource =
    sources.find((s) => s.id === (highlight?.sourceId || selectedSourceId)) || sources[0] || null

  const bbox =
    highlight && activeSource && highlight.sourceId === activeSource.id ? highlight.bbox : null

  const handleUpload = (e: React.ChangeEvent<HTMLInputElement>) => {
    const files = e.target.files
    if (!files) return
    const MAX_BYTES = 8 * 1024 * 1024
    const SAFE_IMAGE_MIMES = new Set(['image/png', 'image/jpeg', 'image/webp', 'image/gif'])
    Array.from(files).forEach((file) => {
      if (file.size > MAX_BYTES) {
        alert(`${file.name} exceeds the 8 MB safety limit.`)
        return
      }
      if (file.type === 'image/svg+xml') {
        alert('SVG files are blocked for security. Please upload PNG, JPEG, WebP, or PDF.')
        return
      }
      const reader = new FileReader()
      if (SAFE_IMAGE_MIMES.has(file.type) || file.type.startsWith('audio/')) {
        const kind = file.type.startsWith('image/') ? 'image' : 'audio'
        reader.onload = () =>
          onAddSource({
            title: file.name,
            kind,
            mime_type: file.type,
            data_base64: String(reader.result || ''),
            enabled: true,
          })
        reader.readAsDataURL(file)
      } else {
        reader.onload = () =>
          onAddSource({
            title: file.name,
            kind: 'text',
            mime_type: 'text/plain',
            content_text: String(reader.result || ''),
            enabled: true,
          })
        reader.readAsText(file)
      }
    })
    e.target.value = ''
  }

  const renderMultiHighlightedText = (text: string) => {
    if (!activeSource) return text
    const phrases: string[] = []
    if (highlight?.sourceId === activeSource.id && highlight.quote) {
      phrases.push(highlight.quote.trim())
    }
    if (analysis) {
      const keyIds = new Set(analysis.key_evidence_claim_ids || [])
      const prioritized = [
        ...analysis.claims.filter((c) => keyIds.has(c.id)),
        ...analysis.claims.filter((c) => !keyIds.has(c.id) && c.verification_status === 'conflict'),
      ]
      prioritized
        .filter((c) => c.source_id === activeSource.id && c.source_quote && c.source_quote.length >= 4)
        .slice(0, 4)
        .forEach((c) => {
          const q = c.source_quote.trim().slice(0, 90)
          if (q && !phrases.includes(q)) phrases.push(q)
        })
    }
    if (phrases.length === 0) return text

    try {
      const pattern = phrases
        .sort((a, b) => b.length - a.length)
        .map((p) => escapeRegExp(p))
        .join('|')
      const regex = new RegExp(`(${pattern})`, 'gi')
      const activeQuoteLower = (highlight?.quote || '').trim().toLowerCase()
      return text.split(regex).map((part, idx) => {
        const lower = part.toLowerCase()
        const isMatch = phrases.some((p) => p.toLowerCase() === lower)
        if (!isMatch) return <React.Fragment key={idx}>{part}</React.Fragment>
        const isFocused = activeQuoteLower && lower === activeQuoteLower
        return (
          <mark
            key={idx}
            className={`rounded-sm px-0.5 text-[#1A1917] ${
              isFocused ? 'bg-[#FDE047] ring-1 ring-[#CA8A04]' : 'bg-[#FEF08A]'
            }`}
          >
            {part}
          </mark>
        )
      })
    } catch {
      return text
    }
  }

  return (
    <aside className="no-print lg:sticky lg:top-20">
      <div className="bg-surface border border-line rounded-xl p-5 space-y-3">
        <div className="flex items-center justify-between gap-2">
          <h2 className="font-serif text-[18px] font-bold text-ink">Source</h2>
          <input
            ref={fileInputRef}
            type="file"
            multiple
            accept="image/png,image/jpeg,image/webp,image/gif,audio/webm,audio/mpeg,audio/wav,audio/mp4,audio/ogg,.txt"
            onChange={handleUpload}
            className="hidden"
          />
          <button
            onClick={() => fileInputRef.current?.click()}
            className="px-3 py-1 rounded-lg border border-line bg-surface hover:bg-subtle text-xs font-medium text-ink transition-colors"
          >
            Add source
          </button>
        </div>

        {sources.length > 1 && (
          <div className="flex flex-wrap gap-1.5">
            {sources.map((src, idx) => {
              const active = activeSource?.id === src.id
              const isAuto = /^(screenshot|img[_-]|pxl[_-]|whatsapp image|photo|image\b|scan)/i.test(
                src.title.trim()
              )
              const tabLabel =
                isAuto && src.kind === 'image'
                  ? `Photo ${idx + 1}`
                  : src.title.replace(/\.(png|jpg|jpeg|webp|gif|pdf|txt|webm|mp3)$/i, '').replace(/_/g, ' ').slice(0, 20)
              return (
                <button
                  key={src.id}
                  onClick={() => {
                    onSelectSource(src.id)
                    if (highlight && highlight.sourceId !== src.id) onClearHighlight()
                  }}
                  className={`px-2.5 py-1 rounded-md text-xs font-medium transition-colors ${
                    active ? 'bg-ink text-white' : 'bg-subtle text-muted hover:text-ink'
                  }`}
                >
                  {tabLabel}
                </button>
              )
            })}
          </div>
        )}

        {activeSource && (
          <>
            <p className="text-xs text-muted leading-relaxed">
              {(() => {
                const isAuto = /^(screenshot|img[_-]|pxl[_-]|whatsapp image|photo|image\b|scan)/i.test(
                  activeSource.title.trim()
                )
                if (sources.length === 1 && activeSource.kind === 'text') return 'Your note'
                if (activeSource.kind === 'image' && isAuto) {
                  return sources.length === 1 ? 'Your photo' : `Photo (${activeSource.id})`
                }
                if (sources.length === 1 && activeSource.kind === 'audio') return 'Your voice note'
                return activeSource.title
                  .replace(/\.(png|jpg|jpeg|webp|gif|pdf|txt|webm|mp3)$/i, '')
                  .replace(/_/g, ' ')
              })()}
              . Highlighted lines are what this advice is based on.
            </p>

            {activeSource.kind === 'image' && activeSource.data_base64 ? (
              <div className="relative rounded-lg overflow-hidden border border-line bg-canvas">
                <img
                  src={activeSource.data_base64}
                  alt={activeSource.title}
                  className="w-full h-auto block"
                />
                {bbox && (() => {
                  const padY = 14
                  const padX = 12
                  const y1 = Math.max(0, bbox[0] - padY)
                  const x1 = Math.max(0, bbox[1] - padX)
                  const y2 = Math.min(1000, bbox[2] + padY)
                  const x2 = Math.min(1000, bbox[3] + padX)
                  return (
                    <div
                      style={{
                        top: `${y1 / 10}%`,
                        left: `${x1 / 10}%`,
                        height: `${Math.max(5.5, (y2 - y1) / 10)}%`,
                        width: `${Math.max(10, (x2 - x1) / 10)}%`,
                      }}
                      className="absolute border-2 border-[#D97706] bg-[#FDE047]/20 rounded pointer-events-none transition-all duration-200"
                    >
                      {highlight?.claimLabel && (
                        <span className="absolute -top-5 left-0 bg-[#1A1917] text-[#FDE68A] text-[10px] font-medium px-1.5 py-0.5 rounded whitespace-nowrap shadow">
                          {highlight.claimLabel}
                        </span>
                      )}
                    </div>
                  )
                })()}
              </div>
            ) : activeSource.kind === 'audio' && activeSource.data_base64 ? (
              <audio controls src={activeSource.data_base64} className="w-full h-9" />
            ) : (
              <div className="text-[13px] leading-[1.65] text-ink whitespace-pre-wrap max-h-[68vh] overflow-y-auto pr-1">
                {renderMultiHighlightedText(activeSource.content_text || '')}
              </div>
            )}
          </>
        )}
      </div>
    </aside>
  )
}
