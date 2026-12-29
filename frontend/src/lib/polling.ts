/**
 * Polling helper for React Query `refetchInterval` callbacks (SLOP-008).
 * Always halts polling when the query enters an error state so failing
 * endpoints do not spin in an infinite retry loop.
 */
export function pollWhile<TData>(
  query: { state: { status: string; data: TData | undefined } },
  intervalMs: number,
  shouldContinue: (data: TData | undefined) => boolean,
): number | false {
  if (query.state.status === 'error') return false
  return shouldContinue(query.state.data) ? intervalMs : false
}
