const REGISTER_LABELS: Record<string, string> = {
  casual: 'Casual',
  under_pressure: 'Under pressure',
  lying: 'Lying',
  formal: 'Formal',
  to_authority: 'To authority',
  guarded: 'Guarded',
  vulnerable: 'Vulnerable',
  banter: 'Banter',
}

export function formatRegister(tag: string): string {
  const clean = tag.trim()
  if (!clean) return ''
  return REGISTER_LABELS[clean] ?? clean.replace(/_/g, ' ')
}

export const ORIGIN_LABELS: Record<string, string> = {
  author: 'Author',
  harvested: 'From scene',
  audition: 'Audition',
}
