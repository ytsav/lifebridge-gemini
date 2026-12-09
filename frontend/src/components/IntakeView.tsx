import React, { useRef, useState } from 'react'
import { ArrowRight, CloudRain, FileImage, FileText, Mic, Paperclip, Square, X } from 'lucide-react'
import { fetchLiveContext } from '../api'
import type { SampleMeta, SourceItem } from '../types'

interface IntakeViewProps {
  sources: SourceItem[]
  samples: SampleMeta[]
  draftText: string
  onDraftTextChange: (val: string) => void
  onAddSource: (src: Omit<SourceItem, 'id'>) => void
  onRemoveSource: (id: string) => void
  onLoadAndRunSample: (sampleId: string) => void
  onRun: () => void
  cityHint: string
  onCityHintChange: (city: string) => void
}

const SAMPLE_COPY: Record<string, { title: string; note: string }> = {
  real_handwritten_opd: {
    title: 'Real handwritten hospital OPD slip (photo only)',
    note: '1 real handwritten photo · Gemini reads doctor handwriting live, flags unclear lines & organizes tests, rooms & dates',
  },
  medical_reconciliation: {
    title: 'Conflicting prescriptions & smudged dose',
    note: '2 images + caregiver note · checks NIH RxNorm, OpenFDA & kidney lab thresholds',
  },
  crisis_warroom: {
    title: 'Flood SOS forwards & live Chennai weather',
    note: '3 WhatsApp texts · deduplicates phone numbers & checks Open-Meteo telemetry',
  },
  clean_medical: {
    title: 'Clean prescription (negative control)',
    note: '1 image · verifies zero false alarms when no conflict exists',
  },
}

export const IntakeView: React.FC<IntakeViewProps> = ({
  sources,
  samples,
  draftText,
  onDraftTextChange,
  onAddSource,
  onRemoveSource,
  onLoadAndRunSample,
  onRun,
  cityHint,
  onCityHintChange,
}) => {
  const fileInputRef = useRef<HTMLInputElement>(null)
  const [isRecording, setIsRecording] = useState(false)
  const mediaRecorderRef = useRef<MediaRecorder | null>(null)
  const audioChunksRef = useRef<Blob[]>([])

  const [showLiveInput, setShowLiveInput] = useState(false)
  const [liveCity, setLiveCity] = useState(cityHint || 'New Delhi, India')
  const [loadingLive, setLoadingLive] = useState(false)
  const [liveErr, setLiveErr] = useState<string | null>(null)
  const [dragOver, setDragOver] = useState(false)

  const ingestFiles = (files: FileList | null) => {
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
      if (SAFE_IMAGE_MIMES.has(file.type) || file.type.startsWith('audio/') || file.type === 'application/pdf') {
        const kind = file.type.startsWith('audio/') ? 'audio' : file.type.startsWith('image/') ? 'image' : 'text'
        reader.onload = () =>
          onAddSource({
            title: file.name,
            kind,
            mime_type: file.type,
            data_base64: String(reader.result || ''),
            content_text: file.type === 'application/pdf' ? `[PDF Document attached: ${file.name}]` : undefined,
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
  }

  const toggleRecording = async () => {
    if (isRecording) {
      mediaRecorderRef.current?.stop()
      setIsRecording(false)
      return
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true })
      const preferredMime = ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4', 'audio/ogg'].find(
        (m) => typeof MediaRecorder.isTypeSupported === 'function' && MediaRecorder.isTypeSupported(m)
      )
      const recorder = preferredMime
        ? new MediaRecorder(stream, { mimeType: preferredMime })
        : new MediaRecorder(stream)
      audioChunksRef.current = []
      recorder.ondataavailable = (ev) => {
        if (ev.data.size > 0) audioChunksRef.current.push(ev.data)
      }
      recorder.onstop = () => {
        const cleanMime = (recorder.mimeType || preferredMime || 'audio/webm').split(';')[0]
        const blob = new Blob(audioChunksRef.current, { type: cleanMime })
        stream.getTracks().forEach((t) => t.stop())
        if (blob.size === 0) return
        const reader = new FileReader()
        reader.onload = () =>
          onAddSource({
            title: `Voice note (${new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })})`,
            kind: 'audio',
            mime_type: cleanMime,
            data_base64: String(reader.result || ''),
            enabled: true,
          })
        reader.readAsDataURL(blob)
      }
      mediaRecorderRef.current = recorder
      recorder.start()
      setIsRecording(true)
    } catch {
      alert('Microphone access was denied or is unavailable.')
    }
  }

  const handleAttachLive = async () => {
    if (!liveCity.trim()) return
    setLoadingLive(true)
    setLiveErr(null)
    try {
      const env = await fetchLiveContext({ city: liveCity.trim() })
      onCityHintChange(liveCity.trim())
      const w = env.weather || {}
      const aq = env.aqi || {}
      const facLines = ((env.facilities || []) as Array<{ name: string; kind: string; distance_km?: number }>)
        .slice(0, 4)
        .map((f) => `- ${f.name} (${f.kind}, ${f.distance_km} km)`)
        .join('\n')
      onAddSource({
        title: `Live weather · ${liveCity.trim().split(',')[0]}`,
        kind: 'live_data',
        mime_type: 'text/plain',
        content_text: [
          `Location: ${env.location_name}`,
          `Live Weather (Open-Meteo): ${w.temperature_c}°C, Rain ${w.rain_mm} mm, Wind ${w.wind_kmh} km/h`,
          `Live Air Quality (Open-Meteo): US AQI ${aq.us_aqi}, PM2.5 ${aq.pm2_5} ug/m3`,
          `Nearby facilities (OpenStreetMap):\n${facLines || 'None found within 4.5 km'}`,
        ].join('\n'),
        enabled: true,
      })
      setShowLiveInput(false)
    } catch (e: unknown) {
      setLiveErr(e instanceof Error ? e.message : 'Could not look up that city')
    } finally {
      setLoadingLive(false)
    }
  }

  const canRun = sources.length > 0 || draftText.trim().length > 0

  return (
    <main id="main-content" className="mx-auto w-full max-w-2xl px-5 pt-[clamp(2.5rem,9vh,6rem)] pb-20">
      <div className="space-y-3 mb-8">
        <h1 className="font-serif fluid-display text-ink font-medium">
          Turn messy records into verified actions.
        </h1>
        <p className="text-[15px] text-muted leading-relaxed max-w-[56ch]">
          Drop prescriptions, lab reports, voice notes, or crisis forwards. Every extracted fact is checked against NIH
          RxNorm, OpenFDA, or live weather before any step is suggested.
        </p>
      </div>

      {/* Unified Composer */}
      <div
        onDragOver={(e) => {
          e.preventDefault()
          setDragOver(true)
        }}
        onDragLeave={() => setDragOver(false)}
        onDrop={(e) => {
          e.preventDefault()
          setDragOver(false)
          ingestFiles(e.dataTransfer.files)
        }}
        className={`rounded-xl bg-surface border transition-colors ${
          dragOver ? 'border-accent bg-accent-soft/40' : 'border-line'
        }`}
      >
        <textarea
          value={draftText}
          onChange={(e) => onDraftTextChange(e.target.value)}
          rows={4}
          placeholder="Paste a messy message, clinical note, or WhatsApp forward — or drop photos and audio files anywhere here…"
          className="w-full resize-none bg-transparent px-4 pt-4 pb-2 text-[15px] leading-relaxed text-ink placeholder:text-faint focus:outline-none"
        />

        {/* Attached source chips */}
        {sources.length > 0 && (
          <div className="px-4 pb-3 flex flex-wrap gap-2">
            {sources.map((src) => {
              const Icon =
                src.kind === 'image'
                  ? FileImage
                  : src.kind === 'audio'
                  ? Mic
                  : src.kind === 'live_data'
                  ? CloudRain
                  : FileText
              return (
                <span
                  key={src.id}
                  className="inline-flex items-center gap-1.5 text-xs bg-subtle text-ink px-2.5 py-1 rounded-md border border-line"
                >
                  <Icon className="w-3.5 h-3.5 text-muted" />
                  <span className="max-w-[180px] truncate">{src.title}</span>
                  <button
                    onClick={() => onRemoveSource(src.id)}
                    aria-label={`Remove ${src.title}`}
                    className="text-faint hover:text-danger ml-0.5"
                  >
                    <X className="w-3 h-3" />
                  </button>
                </span>
              )
            })}
          </div>
        )}

        {/* Inline live weather bar */}
        {showLiveInput && (
          <div className="mx-4 mb-3 p-3 rounded-lg bg-canvas border border-line flex flex-col sm:flex-row gap-2">
            <input
              value={liveCity}
              onChange={(e) => setLiveCity(e.target.value)}
              placeholder="City (e.g., Chennai, India)"
              className="flex-1 bg-surface border border-line rounded-md px-3 py-1.5 text-sm focus:outline-none focus:border-accent"
            />
            <div className="flex gap-2">
              <button
                onClick={handleAttachLive}
                disabled={loadingLive}
                className="px-3 py-1.5 rounded-md bg-ink text-white text-xs font-medium hover:opacity-90 disabled:opacity-50"
              >
                {loadingLive ? 'Fetching…' : 'Attach'}
              </button>
              <button
                onClick={() => setShowLiveInput(false)}
                className="px-2.5 py-1.5 rounded-md text-xs text-muted hover:text-ink"
              >
                Cancel
              </button>
            </div>
            {liveErr && <p className="text-xs text-danger w-full">{liveErr}</p>}
          </div>
        )}

        {/* Composer footer toolbar */}
        <div className="px-3 py-2.5 border-t border-line flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-1">
            <input
              ref={fileInputRef}
              type="file"
              multiple
              accept="image/png,image/jpeg,image/webp,image/gif,audio/webm,audio/mpeg,audio/wav,audio/mp4,audio/x-m4a,audio/ogg,.m4a,application/pdf,.txt,.csv,.json"
              onChange={(e) => {
                ingestFiles(e.target.files)
                e.target.value = ''
              }}
              className="hidden"
            />
            <button
              onClick={() => fileInputRef.current?.click()}
              className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-md text-xs font-medium text-muted hover:text-ink hover:bg-subtle transition-colors"
            >
              <Paperclip className="w-3.5 h-3.5" /> Photo / PDF / file
            </button>
            <button
              onClick={toggleRecording}
              className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-md text-xs font-medium transition-colors ${
                isRecording
                  ? 'bg-danger-soft text-danger'
                  : 'text-muted hover:text-ink hover:bg-subtle'
              }`}
            >
              {isRecording ? (
                <Square className="w-3.5 h-3.5 fill-current" />
              ) : (
                <Mic className="w-3.5 h-3.5" />
              )}
              {isRecording ? 'Stop' : 'Voice'}
            </button>
            <button
              onClick={() => setShowLiveInput((v) => !v)}
              className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-md text-xs font-medium text-muted hover:text-ink hover:bg-subtle transition-colors"
            >
              <CloudRain className="w-3.5 h-3.5" /> Live weather
            </button>
          </div>

          <button
            onClick={onRun}
            disabled={!canRun}
            className="inline-flex items-center gap-1.5 px-4 py-1.5 rounded-md bg-accent hover:bg-accent-hover disabled:opacity-35 text-white text-sm font-medium transition-colors"
          >
            Verify & build actions
            <ArrowRight className="w-4 h-4" />
          </button>
        </div>
      </div>

      {/* Understated real test cases */}
      {samples.length > 0 && (
        <div className="mt-10 pt-6 border-t border-line">
          <p className="text-xs font-medium text-faint mb-3">Or inspect a ready-made test case</p>
          <div className="divide-y divide-line">
            {samples.map((s) => {
              const copy = SAMPLE_COPY[s.id] || { title: s.title, note: s.description }
              return (
                <button
                  key={s.id}
                  onClick={() => onLoadAndRunSample(s.id)}
                  className="w-full py-3 flex items-baseline justify-between gap-4 text-left group"
                >
                  <div className="min-w-0">
                    <span className="text-sm font-medium text-ink group-hover:text-accent transition-colors">
                      {copy.title}
                    </span>
                    <p className="text-xs text-muted mt-0.5">{copy.note}</p>
                  </div>
                  <span className="text-xs text-faint group-hover:text-accent shrink-0 transition-colors">
                    Run →
                  </span>
                </button>
              )
            })}
          </div>
        </div>
      )}
    </main>
  )
}
