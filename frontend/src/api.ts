import type {
  ActionItem,
  AgentStep,
  AnalysisResult,
  ExtractedClaim,
  SampleMeta,
  SourceItem,
  SummaryBullet,
} from './types'

export async function checkHealth(): Promise<{
  status: string
  gemini_configured: boolean
  model: string
}> {
  const res = await fetch('/api/health')
  return res.json()
}

export async function fetchSamples(): Promise<SampleMeta[]> {
  const res = await fetch('/api/samples')
  const data = await res.json()
  return data.samples || []
}

export async function loadSample(sampleId: string): Promise<{
  id: string
  city_hint?: string | null
  sources: SourceItem[]
}> {
  const res = await fetch(`/api/samples/${sampleId}`)
  if (!res.ok) throw new Error('Failed to load sample')
  return res.json()
}

export async function fetchLiveContext(params: {
  city?: string
  lat?: number
  lon?: number
}): Promise<Record<string, any>> {
  const res = await fetch('/api/live-context', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(params),
  })
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: 'Live lookup failed' }))
    throw new Error(err.detail || 'Live lookup failed')
  }
  return res.json()
}

export async function streamAnalysis(
  payload: {
    sources: SourceItem[]
    city_hint?: string | null
    lat?: number | null
    lon?: number | null
    api_key_override?: string | null
  },
  callbacks: {
    onStep: (step: AgentStep) => void
    onResult: (result: AnalysisResult) => void
    onError: (message: string) => void
  }
): Promise<void> {
  const res = await fetch('/api/analyze/stream', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })

  if (!res.ok || !res.body) {
    const txt = await res.text()
    callbacks.onError(txt || 'Stream failed')
    return
  }

  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''

  while (true) {
    const { value, done } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })

    const chunks = buffer.split('\n\n')
    buffer = chunks.pop() || ''

    for (const chunk of chunks) {
      const lines = chunk.split('\n')
      let eventType = 'message'
      let dataStr = ''
      for (const line of lines) {
        if (line.startsWith('event:')) eventType = line.slice(6).trim()
        else if (line.startsWith('data:')) dataStr += line.slice(5).trim()
      }
      if (!dataStr) continue
      try {
        const parsed = JSON.parse(dataStr)
        if (eventType === 'step') callbacks.onStep(parsed as AgentStep)
        else if (eventType === 'result') callbacks.onResult(parsed as AnalysisResult)
        else if (eventType === 'error') callbacks.onError(parsed.message || 'Analysis error')
      } catch {
        // ignore partial chunk
      }
    }
  }
}

export async function confirmClaim(params: {
  analysis: AnalysisResult
  claim_id: string
  action: 'confirm' | 'edit' | 'hold'
  updated_value?: string
  user_note?: string
}): Promise<AnalysisResult> {
  const res = await fetch('/api/confirm-claim', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(params),
  })
  if (!res.ok) throw new Error('Confirmation failed')
  return res.json()
}

export async function askGroundedQA(params: {
  question: string
  sources: SourceItem[]
  analysis: AnalysisResult
  api_key_override?: string | null
}): Promise<{ answer: string; cited_source_ids: string[]; cited_claim_ids: string[] }> {
  const res = await fetch('/api/qa', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(params),
  })
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: 'Q&A failed' }))
    throw new Error(err.detail || 'Q&A failed')
  }
  return res.json()
}

export async function translateStudio(params: {
  hero_headline?: string
  bottom_line?: string
  summary_bullets: SummaryBullet[]
  checklist: ActionItem[]
  target_language: string
  api_key_override?: string | null
}): Promise<{
  hero_headline?: string
  bottom_line?: string
  summary_bullets: { id: string; text: string }[]
  checklist: { id: string; text: string; rationale: string }[]
}> {
  const res = await fetch('/api/translate', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(params),
  })
  if (!res.ok) throw new Error('Translation failed')
  return res.json()
}

export async function downloadICS(params: {
  title: string
  checklist: ActionItem[]
  claims: ExtractedClaim[]
}): Promise<void> {
  const res = await fetch('/api/export/ics', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(params),
  })
  if (!res.ok) throw new Error('ICS export failed')
  const blob = await res.blob()
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = 'lifebridge-verified-schedule.ics'
  a.click()
  URL.revokeObjectURL(url)
}
