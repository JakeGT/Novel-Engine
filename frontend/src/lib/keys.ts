let rowSequence = 0

/** Monotonic client-side key for editable form rows (SLOP-059). */
export function nextRowKey(prefix = 'row'): string {
  rowSequence += 1
  return `${prefix}-${rowSequence}`
}
