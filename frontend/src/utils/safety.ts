/** Shared safety, PII redaction, URL validation, and human source label utilities. */
import type { SourceItem } from '../types'

const PHONE_REGEX = /(?:\+\d{1,3}[\s-]?)?(?:\(\d{2,4}\)[\s-]?|\b\d{3,5}[\s-]?)\d{3,5}[\s-]?\d{3,5}\b/g
const EMAIL_REGEX = /[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/g
const INITIAL_NAME_REGEX = /\b([A-Z]\.\s*[A-Z][a-z]+)\b/g
const AUTO_FILE_REGEX = /^(screenshot|img[_-]|pxl[_-]|whatsapp image|photo|image\b|scan)/i
const EXT_REGEX = /\.(png|jpg|jpeg|webp|gif|pdf|txt|webm|mp3|m4a)$/i

export function redactText(text: string, enabled: boolean): string {
  if (!enabled) return text
  return text
    .replace(PHONE_REGEX, '[redacted phone]')
    .replace(EMAIL_REGEX, '[redacted email]')
    .replace(INITIAL_NAME_REGEX, '[redacted name]')
}

export function safeHttpUrl(url?: string | null): string | undefined {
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

export function formatSourceLabel(sources: SourceItem[], sid: string): string {
  const s = sources.find((x) => x.id === sid)
  if (!s) return 'your note'
  const isAutoFile = AUTO_FILE_REGEX.test(s.title.trim())
  if (sources.length === 1) {
    if (s.kind === 'image') return isAutoFile ? 'your photo' : s.title.replace(EXT_REGEX, '').replace(/_/g, ' ')
    if (s.kind === 'audio') return 'your voice note'
    if (s.mime_type === 'application/pdf') return 'your PDF'
    if (s.kind === 'text') return 'your note'
  }
  if (isAutoFile && s.kind === 'image') return `photo (${s.id})`
  return s.title.replace(EXT_REGEX, '').replace(/_/g, ' ')
}
