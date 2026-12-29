export type DismissalReason = 'intended' | 'not_a_problem' | 'other'

export const DISMISSAL_REASONS: { value: DismissalReason; label: string }[] = [
  { value: 'intended', label: 'Intended' },
  { value: 'not_a_problem', label: 'Not a problem' },
  { value: 'other', label: 'Other reason' },
]

export const MAX_DISMISSAL_REASON = 200

/** "Intended", "Not a problem", or the author's own words in quotation marks. */
export function dismissalReasonText(dismissal: { reason: string; note?: string | null }): string {
  if (dismissal.reason === 'other') return `“${dismissal.note ?? ''}”`
  return DISMISSAL_REASONS.find((item) => item.value === dismissal.reason)?.label ?? 'Dismissed'
}
