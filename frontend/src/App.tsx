import React, { useEffect, useState } from 'react'
import { KeyRound, SlidersHorizontal, X } from 'lucide-react'
import {
  askGroundedQA,
  checkHealth,
  confirmClaim,
  downloadICS,
  fetchSamples,
  loadSample,
  streamAnalysis,
  translateStudio,
} from './api'
import { IntakeView } from './components/IntakeView'
import { SourceRail } from './components/SourceRail'
import { WorkspaceView, type BottomDrawer } from './components/WorkspaceView'
import type {
  AgentStep,
  AnalysisResult,
  HighlightFocus,
  SampleMeta,
  SourceItem,
} from './types'

export default function App() {
  const [sources, setSources] = useState<SourceItem[]>([])
  const [draftText, setDraftText] = useState<string>('')
  const [selectedSourceId, setSelectedSourceId] = useState<string | null>(null)
  const [highlight, setHighlight] = useState<HighlightFocus | null>(null)
  const [cityHint, setCityHint] = useState<string>('')

  const [samples, setSamples] = useState<SampleMeta[]>([])
  const [geminiConfigured, setGeminiConfigured] = useState<boolean>(true)
  const [apiKeyOverride, setApiKeyOverride] = useState<string>('')
  const [showKeyModal, setShowKeyModal] = useState<boolean>(false)
  const [showOptions, setShowOptions] = useState<boolean>(false)

  const [isRunning, setIsRunning] = useState<boolean>(false)
  const [agentSteps, setAgentSteps] = useState<AgentStep[]>([])
  const [analysis, setAnalysis] = useState<AnalysisResult | null>(null)
  const [errorMessage, setErrorMessage] = useState<string | null>(null)
  const [openDrawer, setOpenDrawer] = useState<BottomDrawer>(null)

  const LANGUAGE_OPTIONS = [
    { value: 'English', label: 'English', locale: 'en-US' },
    { value: 'Hindi', label: 'हिन्दी', locale: 'hi-IN' },
    { value: 'Tamil', label: 'தமிழ்', locale: 'ta-IN' },
    { value: 'Punjabi', label: 'ਪੰਜਾਬੀ', locale: 'pa-IN' },
    { value: 'Bengali', label: 'বাংলা', locale: 'bn-IN' },
    { value: 'Marathi', label: 'मराठी', locale: 'mr-IN' },
    { value: 'Telugu', label: 'తెలుగు', locale: 'te-IN' },
    { value: 'Spanish', label: 'Español', locale: 'es-ES' },
  ] as const

  const [language, setLanguage] = useState<string>('English')
  const [translating, setTranslating] = useState(false)
  const [translatedByLang, setTranslatedByLang] = useState<
    Record<
      string,
      {
        hero_headline?: string
        bottom_line?: string
        checklist: Record<string, { text: string; rationale: string }>
      }
    >
  >({})
  const [isSpeaking, setIsSpeaking] = useState(false)

  const [largeText, setLargeText] = useState<boolean>(false)
  const [redactPII, setRedactPII] = useState<boolean>(false)

  const inWorkspace = isRunning || analysis !== null || agentSteps.length > 0 || errorMessage !== null

  useEffect(() => {
    checkHealth()
      .then((h) => setGeminiConfigured(h.gemini_configured))
      .catch(() => {})
    fetchSamples()
      .then((list) => setSamples(list))
      .catch(() => {})
  }, [])

  const runPipeline = async (activeSources: SourceItem[], city: string) => {
    setIsRunning(true)
    setErrorMessage(null)
    setAgentSteps([])
    setAnalysis(null)
    setHighlight(null)
    setOpenDrawer(null)
    setLanguage('English')
    setTranslatedByLang({})

    await streamAnalysis(
      {
        sources: activeSources,
        city_hint: city || null,
        api_key_override: apiKeyOverride || null,
      },
      {
        onStep: (step) =>
          setAgentSteps((prev) => {
            const idx = prev.findIndex((x) => x.id === step.id)
            if (idx >= 0) {
              const copy = [...prev]
              copy[idx] = step
              return copy
            }
            return [...prev, step]
          }),
        onResult: (result) => {
          setAnalysis(result)
          setLanguage(result.response_language || 'English')
          setIsRunning(false)
        },
        onError: (msg) => {
          setErrorMessage(msg)
          setIsRunning(false)
        },
      }
    )
    setIsRunning(false)
  }

  const handleRunFromIntake = async () => {
    let list = [...sources]
    if (draftText.trim()) {
      const id = `S${list.length + 1}`
      list = [
        ...list,
        {
          id,
          title: 'Pasted note',
          kind: 'text',
          mime_type: 'text/plain',
          content_text: draftText.trim(),
          enabled: true,
        },
      ]
      setSources(list)
      setDraftText('')
    }
    if (list.length === 0) return
    setSelectedSourceId(list[0].id)
    await runPipeline(list, cityHint)
  }

  const handleLoadAndRunSample = async (sampleId: string) => {
    const data = await loadSample(sampleId)
    setSources(data.sources)
    setDraftText('')
    setCityHint(data.city_hint || '')
    setSelectedSourceId(data.sources[0]?.id || null)
    await runPipeline(data.sources, data.city_hint || '')
  }

  const handleAddSource = (src: Omit<SourceItem, 'id'>) => {
    setSources((prev) => {
      const id = `S${prev.length + 1}`
      setSelectedSourceId(id)
      return [...prev, { ...src, id }]
    })
  }

  const handleRemoveSource = (id: string) => {
    setSources((prev) => prev.filter((s) => s.id !== id))
    if (selectedSourceId === id) setSelectedSourceId(null)
  }

  const handleReset = () => {
    if (typeof window !== 'undefined' && 'speechSynthesis' in window) {
      window.speechSynthesis.cancel()
    }
    setIsSpeaking(false)
    setSources([])
    setDraftText('')
    setSelectedSourceId(null)
    setHighlight(null)
    setAgentSteps([])
    setAnalysis(null)
    setErrorMessage(null)
    setCityHint('')
    setOpenDrawer(null)
    setShowOptions(false)
  }

  const handleSelectLanguage = async (targetLang: string) => {
    if (!analysis) return
    const nativeLang = analysis.response_language || 'English'
    if (targetLang.toLowerCase() === nativeLang.toLowerCase() || translatedByLang[targetLang]) {
      setLanguage(targetLang)
      return
    }
    setTranslating(true)
    try {
      const res = await translateStudio({
        hero_headline: analysis.hero_headline,
        bottom_line: analysis.bottom_line,
        summary_bullets: analysis.summary_bullets,
        checklist: analysis.checklist,
        target_language: targetLang,
        api_key_override: apiKeyOverride || null,
      })
      const cMap: Record<string, { text: string; rationale: string }> = {}
      ;(res.checklist || []).forEach((c) => (cMap[c.id] = { text: c.text, rationale: c.rationale }))
      setTranslatedByLang((prev) => ({
        ...prev,
        [targetLang]: {
          hero_headline: res.hero_headline,
          bottom_line: res.bottom_line,
          checklist: cMap,
        },
      }))
      setLanguage(targetLang)
    } catch {
      alert('Translation failed — check your Gemini API key.')
    } finally {
      setTranslating(false)
    }
  }

  const activeTranslation =
    analysis && language.toLowerCase() !== (analysis.response_language || 'English').toLowerCase()
      ? translatedByLang[language] || null
      : null

  const handleToggleListen = () => {
    if (!analysis || typeof window === 'undefined' || !('speechSynthesis' in window)) return
    if (isSpeaking) {
      window.speechSynthesis.cancel()
      setIsSpeaking(false)
      return
    }
    const parts: string[] = [
      activeTranslation?.hero_headline || analysis.hero_headline || analysis.domain_label,
      activeTranslation?.bottom_line || analysis.bottom_line || '',
      ...analysis.checklist.slice(0, 5).map((c) =>
        activeTranslation?.checklist?.[c.id]?.text || c.text
      ),
    ]
    const utter = new SpeechSynthesisUtterance(parts.join('. '))
    const langMatch = LANGUAGE_OPTIONS.find((l) => l.value.toLowerCase() === language.toLowerCase())
    utter.lang = langMatch?.locale || analysis.speech_locale || 'en-US'
    utter.onend = () => setIsSpeaking(false)
    utter.onerror = () => setIsSpeaking(false)
    window.speechSynthesis.cancel()
    window.speechSynthesis.speak(utter)
    setIsSpeaking(true)
  }

  const handleConfirmClaim = async (
    claimId: string,
    action: 'confirm' | 'edit' | 'hold',
    updatedValue?: string
  ) => {
    if (!analysis) return
    const updated = await confirmClaim({
      analysis,
      claim_id: claimId,
      action,
      updated_value: updatedValue,
    })
    setAnalysis(updated)
  }

  const handleAskQA = async (question: string) => {
    if (!analysis) throw new Error('Run verification first')
    return askGroundedQA({
      question,
      sources,
      analysis,
      api_key_override: apiKeyOverride || null,
    })
  }

  const headerBtn =
    'px-2.5 sm:px-3 py-1.5 rounded-lg border border-line bg-surface hover:bg-subtle text-xs font-medium text-ink transition-colors whitespace-nowrap'

  return (
    <div className={`min-h-[100dvh] bg-canvas text-ink ${largeText ? 'large-text' : ''}`}>
      <a
        href="#main-content"
        className="sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-50 focus:px-3 focus:py-2 focus:rounded-lg focus:bg-ink focus:text-white focus:text-xs"
      >
        Skip to main content
      </a>
      {/* Header matching mockup */}
      <header className="no-print border-b border-line bg-surface sticky top-0 z-30">
        <div className="mx-auto max-w-6xl px-5 h-14 flex items-center justify-between gap-4">
          <div className="flex items-center gap-3">
            <button
              onClick={handleReset}
              className="font-serif text-[20px] font-bold tracking-tight text-ink"
            >
              LifeBridge
            </button>
            {inWorkspace && (
              <button onClick={handleReset} className={headerBtn}>
                New check
              </button>
            )}
          </div>

          <div className="flex items-center gap-2 relative">
            {!geminiConfigured && !apiKeyOverride && (
              <button
                onClick={() => setShowKeyModal(true)}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-warn-soft text-warn text-xs font-medium"
              >
                <KeyRound className="w-3.5 h-3.5" /> Add API key
              </button>
            )}

            {inWorkspace && analysis ? (
              <>
                <select
                  aria-label="Output language"
                  disabled={translating}
                  value={language}
                  onChange={(e) => handleSelectLanguage(e.target.value)}
                  className={`${headerBtn} cursor-pointer pr-2`}
                >
                  {LANGUAGE_OPTIONS.map((opt) => (
                    <option key={opt.value} value={opt.value}>
                      {translating && opt.value === language ? '…' : opt.label}
                    </option>
                  ))}
                  {!LANGUAGE_OPTIONS.some((o) => o.value.toLowerCase() === language.toLowerCase()) && (
                    <option value={language}>{language}</option>
                  )}
                </select>
                <button onClick={handleToggleListen} className={headerBtn}>
                  {isSpeaking ? 'Stop' : 'Listen'}
                </button>
                <button onClick={() => window.print()} className={headerBtn}>
                  Print
                </button>
              </>
            ) : (
              <button
                onClick={() => setShowOptions((v) => !v)}
                aria-label="Session options"
                className={`${headerBtn} inline-flex items-center gap-1.5`}
              >
                <SlidersHorizontal className="w-3.5 h-3.5 text-muted" />
                Options
              </button>
            )}

            {showOptions && (
              <div className="absolute right-0 top-10 w-56 rounded-xl bg-surface border border-line shadow-lg p-2 space-y-1 z-40">
                <label className="flex items-center justify-between px-2.5 py-2 rounded hover:bg-subtle text-xs cursor-pointer">
                  <span>Redact names & phones</span>
                  <input
                    type="checkbox"
                    checked={redactPII}
                    onChange={(e) => setRedactPII(e.target.checked)}
                    className="accent-[#1A1917]"
                  />
                </label>
                <label className="flex items-center justify-between px-2.5 py-2 rounded hover:bg-subtle text-xs cursor-pointer">
                  <span>Larger text</span>
                  <input
                    type="checkbox"
                    checked={largeText}
                    onChange={(e) => setLargeText(e.target.checked)}
                    className="accent-[#1A1917]"
                  />
                </label>
                <button
                  onClick={() => {
                    setShowOptions(false)
                    setShowKeyModal(true)
                  }}
                  className="w-full text-left px-2.5 py-2 rounded hover:bg-subtle text-xs text-ink"
                >
                  Gemini API key…
                </button>
              </div>
            )}
          </div>
        </div>
      </header>

      {/* Intake OR Editorial Analysis Workspace (Ditto mockup!) */}
      {!inWorkspace ? (
        <IntakeView
          sources={sources}
          samples={samples}
          draftText={draftText}
          onDraftTextChange={setDraftText}
          onAddSource={handleAddSource}
          onRemoveSource={handleRemoveSource}
          onLoadAndRunSample={handleLoadAndRunSample}
          onRun={handleRunFromIntake}
          cityHint={cityHint}
          onCityHintChange={setCityHint}
        />
      ) : (
        <main id="main-content" className="mx-auto max-w-6xl px-5 py-6 grid grid-cols-1 lg:grid-cols-[minmax(0,1.85fr)_minmax(300px,1fr)] gap-6 items-start">
          <WorkspaceView
            sources={sources}
            agentSteps={agentSteps}
            isRunning={isRunning}
            analysis={analysis}
            errorMessage={errorMessage}
            redactPII={redactPII}
            translation={activeTranslation}
            openDrawer={openDrawer}
            onSetOpenDrawer={setOpenDrawer}
            onDownloadICS={() =>
              analysis &&
              downloadICS({
                title: `LifeBridge: ${analysis.domain_label}`,
                checklist: analysis.checklist,
                claims: analysis.claims,
              })
            }
            onJumpToSource={(focus) => {
              setSelectedSourceId(focus.sourceId)
              setHighlight(focus)
            }}
            onConfirmClaim={handleConfirmClaim}
            onAskQA={handleAskQA}
          />
          <SourceRail
            sources={sources}
            analysis={analysis}
            selectedSourceId={selectedSourceId}
            onSelectSource={setSelectedSourceId}
            onAddSource={handleAddSource}
            highlight={highlight}
            onClearHighlight={() => setHighlight(null)}
          />
        </main>
      )}

      {/* API Key Modal */}
      {showKeyModal && (
        <div
          role="dialog"
          aria-modal="true"
          aria-labelledby="api-key-modal-title"
          className="fixed inset-0 z-50 bg-ink/35 flex items-center justify-center p-4"
        >
          <div className="w-full max-w-md rounded-xl bg-surface border border-line p-6 space-y-4 shadow-xl">
            <div className="flex items-center justify-between">
              <h3 id="api-key-modal-title" className="font-serif text-lg font-bold">Gemini API key</h3>
              <button
                onClick={() => setShowKeyModal(false)}
                aria-label="Close"
                className="text-muted hover:text-ink"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
            <p className="text-sm text-muted leading-relaxed">
              {geminiConfigured
                ? 'A server key is configured. You can optionally override it in browser memory for this session.'
                : 'Paste a Gemini API key below (kept strictly in browser memory) or set GEMINI_API_KEY in .env.'}
            </p>
            <input
              type="password"
              autoComplete="off"
              spellCheck={false}
              value={apiKeyOverride}
              onChange={(e) => setApiKeyOverride(e.target.value)}
              placeholder="AIza..."
              className="w-full bg-surface border border-line rounded-lg px-3 py-2 text-sm font-mono focus:outline-none focus:border-ink"
            />
            <div className="flex justify-end">
              <button
                onClick={() => setShowKeyModal(false)}
                className="px-4 py-1.5 rounded-lg bg-[#1A1917] text-white text-sm font-medium hover:opacity-90"
              >
                Save
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
