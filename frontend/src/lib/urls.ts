/**
 * URL validation helpers for author-supplied or model-supplied external links.
 * Rejects dangerous schemes such as `javascript:`, `data:`, and `vbscript:`.
 */
export function isSafeHttpUrl(raw: string | null | undefined): boolean {
  if (!raw) return false
  const trimmed = raw.trim()
  if (!trimmed) return false
  try {
    const parsed = new URL(trimmed)
    return parsed.protocol === 'http:' || parsed.protocol === 'https:'
  } catch {
    return false
  }
}

export function safeExternalHref(raw: string | null | undefined): string | undefined {
  if (!raw || !isSafeHttpUrl(raw)) return undefined
  return raw.trim()
}
