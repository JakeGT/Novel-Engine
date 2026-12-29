import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, type BetaLens } from '../api/client'
import {
  Badge,
  Button,
  EmptyState,
  ErrorNotice,
  Field,
  Loading,
  ReadOnlyNotice,
} from '../components/ui'
import { newRequestKey } from '../lib/studio'
import { plural, words } from '../lib/words'
import { scopedKey, useProject } from '../project'

const LENS_OPTIONS: { value: BetaLens; label: string; help: string }[] = [
  {
    value: 'general',
    label: 'General reader',
    help: 'Tracks clarity, emotional pull, character believability, and overall flow.',
  },
  {
    value: 'genre_fan',
    label: 'Genre fan',
    help: 'Watches for foreshadowing, genre beats, world intrigue, and plot twists.',
  },
  {
    value: 'skeptic',
    label: 'Sharp skeptic',
    help: 'Questions plot holes, unearned leaps, unclear geography, and shaky motives.',
  },
  {
    value: 'pacing',
    label: 'Pacing reader',
    help: 'Notices momentum, tension dips, drag, and info-dumps scene by scene.',
  },
]

const LENS_LABEL: Record<string, string> = Object.fromEntries(
  LENS_OPTIONS.map((opt) => [opt.value, opt.label]),
)

const STATUS_LABEL: Record<string, string> = {
  queued: 'Queued',
  running: 'Reading',
  completed: 'Finished',
  failed: 'Failed',
  cancelled: 'Stopped',
}

interface TakeawayEntry {
  fact_or_reveal: string
  scene_number: number | null
  explanation: string
}

interface TakeawayShape {
  missed_reveals: TakeawayEntry[]
  telegraphed_twists: TakeawayEntry[]
  landed_reveals: TakeawayEntry[]
  unintended_confusions: string[]
  overall_verdict: string
}

function asEntries(value: unknown): TakeawayEntry[] {
  if (!Array.isArray(value)) return []
  return value
    .filter((item): item is Record<string, unknown> => Boolean(item && typeof item === 'object'))
    .map((item) => ({
      fact_or_reveal: typeof item.fact_or_reveal === 'string' ? item.fact_or_reveal : '',
      scene_number: typeof item.scene_number === 'number' ? item.scene_number : null,
      explanation: typeof item.explanation === 'string' ? item.explanation : '',
    }))
    .filter((entry) => entry.fact_or_reveal || entry.explanation)
}

function asStrings(value: unknown): string[] {
  if (!Array.isArray(value)) return []
  return value.filter((item): item is string => typeof item === 'string' && item.trim().length > 0)
}

function parseTakeaway(raw: unknown): TakeawayShape | null {
  if (!raw || typeof raw !== 'object') return null
  const obj = raw as Record<string, unknown>
  const parsed: TakeawayShape = {
    missed_reveals: asEntries(obj.missed_reveals),
    telegraphed_twists: asEntries(obj.telegraphed_twists),
    landed_reveals: asEntries(obj.landed_reveals),
    unintended_confusions: asStrings(obj.unintended_confusions),
    overall_verdict: typeof obj.overall_verdict === 'string' ? obj.overall_verdict : '',
  }
  const hasAnything =
    parsed.overall_verdict.length > 0 ||
    parsed.missed_reveals.length > 0 ||
    parsed.telegraphed_twists.length > 0 ||
    parsed.landed_reveals.length > 0 ||
    parsed.unintended_confusions.length > 0
  return hasAnything ? parsed : null
}

/**
 * Spoiler-Free Simulated Beta Reader page (ADR-031, WRT-005).
 * Reads written scenes strictly in reading order without ever seeing canon secrets
 * or plan summaries, then compares final takeaways against intended reveals.
 */
export function BetaReaderPage() {
  const { scope, canWrite } = useProject()
  const client = useQueryClient()
  const base = `/projects/${scope.projectId}`

  const requestKeyRef = useRef<string>(newRequestKey())
  const [scopeKind, setScopeKind] = useState<'whole' | 'arc' | 'beat' | 'range'>('whole')
  const [scopeId, setScopeId] = useState('')
  const [startScene, setStartScene] = useState('1')
  const [endScene, setEndScene] = useState('10')
  const [lens, setLens] = useState<BetaLens>('general')
  const [customLens, setCustomLens] = useState('')
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null)

  const outlineQuery = useQuery({
    queryKey: scopedKey(scope, 'plan'),
    queryFn: () => api.outline(scope),
  })
  const runsQuery = useQuery({
    queryKey: scopedKey(scope, 'beta-reader-runs'),
    queryFn: () => api.listBetaReaderRuns(scope),
    refetchInterval: (query) => {
      if (query.state.status === 'error') return false
      const active = (query.state.data?.items ?? []).some(
        (r) => r.status === 'queued' || r.status === 'running',
      )
      return active ? 3_000 : false
    },
  })

  const runs = runsQuery.data?.items ?? []
  const activeRunId = runs.find((r) => r.id === selectedRunId)?.id ?? runs[0]?.id ?? null

  const detailQuery = useQuery({
    queryKey: scopedKey(scope, 'beta-reader-run', activeRunId ?? ''),
    queryFn: () => api.getBetaReaderRun(scope, activeRunId as string),
    enabled: Boolean(activeRunId),
    refetchInterval: (query) => {
      if (query.state.status === 'error') return false
      const st = query.state.data?.run.status
      return st === 'queued' || st === 'running' ? 3_000 : false
    },
  })

  const parts = (outlineQuery.data?.items ?? []).filter(
    (item) => item.kind === (scopeKind === 'arc' ? 'arc' : 'beat'),
  )

  const startNum = Math.max(1, Number(startScene) || 1)
  const endNum = Math.max(1, Number(endScene) || 1)
  const rangeInvalid = scopeKind === 'range' && startNum > endNum

  const buildPayload = () => ({
    scope_kind: scopeKind,
    scope_id: scopeKind === 'arc' || scopeKind === 'beat' ? scopeId || parts[0]?.id || null : null,
    start_scene: scopeKind === 'range' ? startNum : null,
    end_scene: scopeKind === 'range' ? endNum : null,
    lens,
    custom_lens: customLens.trim(),
  })

  const estimate = useMutation({
    mutationFn: () => api.estimateBetaReader(scope, buildPayload()),
  })

  const startRun = useMutation({
    mutationFn: () => api.startBetaReaderRun(scope, buildPayload(), requestKeyRef.current),
    onSuccess: (res) => {
      requestKeyRef.current = newRequestKey()
      setSelectedRunId(res.run.id)
      void client.invalidateQueries({ queryKey: scopedKey(scope, 'beta-reader-runs') })
    },
  })

  const cancelRun = useMutation({
    mutationFn: (jobId: string) => api.cancelJob(scope, jobId),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: scopedKey(scope, 'beta-reader-runs') })
      if (activeRunId) {
        void client.invalidateQueries({
          queryKey: scopedKey(scope, 'beta-reader-run', activeRunId),
        })
      }
    },
  })

  const detail = detailQuery.data
  const takeaway = parseTakeaway(detail?.run.takeaway_report)
  const activeIsRunning =
    detail?.run.status === 'queued' || detail?.run.status === 'running'

  return (
    <div className="stack">
      <header className="page-head">
        <div>
          <h1>Simulated beta reader</h1>
          <p className="lede">
            Reads your written scenes one by one with zero access to your story bible secrets, plan
            notes, or future chapters — then compares what it noticed against your intended reveals.
          </p>
        </div>
      </header>

      <ErrorNotice error={outlineQuery.error} prefix="Could not load story plan" />
      <ErrorNotice error={runsQuery.error} prefix="Could not load beta readings" />
      <ErrorNotice error={detailQuery.error} prefix="Could not load reading details" />

      {!canWrite ? (
        <section className="card">
          <ReadOnlyNotice canWrite={canWrite} />
        </section>
      ) : (
        <section className="card stack tight" aria-labelledby="launch-beta-heading">
          <h2 id="launch-beta-heading">Start a spoiler-free reading pass</h2>
          <div className="grid-2">
            <Field label="What to read">
              {(props) => (
                <select
                  {...props}
                  value={scopeKind}
                  onChange={(e) => {
                    setScopeKind(e.target.value as 'whole' | 'arc' | 'beat' | 'range')
                    setScopeId('')
                  }}
                >
                  <option value="whole">Whole manuscript (up to 60 scenes)</option>
                  <option value="arc">One arc</option>
                  <option value="beat">One beat</option>
                  <option value="range">Scene number range</option>
                </select>
              )}
            </Field>
            <Field label="Reader lens">
              {(props) => (
                <select
                  {...props}
                  value={lens}
                  onChange={(e) => setLens(e.target.value as BetaLens)}
                >
                  {LENS_OPTIONS.map((opt) => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </select>
              )}
            </Field>
          </div>

          {(scopeKind === 'arc' || scopeKind === 'beat') && (
            <Field label={scopeKind === 'arc' ? 'Choose arc' : 'Choose beat'}>
              {(props) => (
                <select
                  {...props}
                  value={scopeId || parts[0]?.id || ''}
                  onChange={(e) => setScopeId(e.target.value)}
                >
                  {parts.length === 0 ? (
                    <option value="">No {scopeKind}s in your plan yet</option>
                  ) : (
                    parts.map((p) => (
                      <option key={p.id} value={p.id}>
                        {p.title}
                      </option>
                    ))
                  )}
                </select>
              )}
            </Field>
          )}

          {scopeKind === 'range' && (
            <div className="stack tight">
              <div className="grid-2">
                <Field label="Start scene">
                  {(props) => (
                    <input
                      {...props}
                      type="number"
                      min={1}
                      value={startScene}
                      onChange={(e) => setStartScene(e.target.value)}
                    />
                  )}
                </Field>
                <Field label="End scene">
                  {(props) => (
                    <input
                      {...props}
                      type="number"
                      min={1}
                      value={endScene}
                      onChange={(e) => setEndScene(e.target.value)}
                    />
                  )}
                </Field>
              </div>
              {rangeInvalid && (
                <p className="error-text" role="alert">
                  Start scene must be less than or equal to end scene.
                </p>
              )}
            </div>
          )}

          <Field label="Custom reader note (optional)">
            {(props) => (
              <input
                {...props}
                value={customLens}
                maxLength={300}
                placeholder="Example: Loves maritime mysteries and notices clues about ship manifests."
                onChange={(e) => setCustomLens(e.target.value)}
              />
            )}
          </Field>

          <p className="hint">{LENS_OPTIONS.find((o) => o.value === lens)?.help}</p>

          <div className="actions">
            <Button
              size="sm"
              variant="ghost"
              disabled={estimate.isPending || rangeInvalid}
              onClick={() => estimate.mutate()}
            >
              {estimate.isPending ? 'Estimating…' : 'Estimate tokens'}
            </Button>
            <Button
              size="sm"
              variant="primary"
              icon="spark"
              disabled={startRun.isPending || rangeInvalid}
              onClick={() => startRun.mutate()}
            >
              {startRun.isPending ? 'Starting…' : 'Run beta reader'}
            </Button>
          </div>
          {estimate.data && (
            <p className="notice plain" role="status">
              Will read {plural(estimate.data.written_scenes, 'written scene')} (
              {estimate.data.words.toLocaleString()} words, ~
              {estimate.data.total_tokens.toLocaleString()} tokens).
            </p>
          )}
          <ErrorNotice error={estimate.error} prefix="Could not estimate beta reading" />
          <ErrorNotice error={startRun.error} prefix="Could not start beta reader" />
        </section>
      )}

      {runsQuery.isLoading ? (
        <Loading>Loading past beta readings…</Loading>
      ) : runs.length === 0 ? (
        <EmptyState icon="eye" title="No beta reader passes yet">
          Run a spoiler-free reading pass above to see what a first-time reader catches, misses, or
          guesses early.
        </EmptyState>
      ) : (
        <div className="stack">
          <section className="card stack tight" aria-labelledby="beta-history-heading">
            <h2 id="beta-history-heading">Saved readings</h2>
            <div className="actions" role="group" aria-label="Choose a saved reading">
              {runs.map((r) => (
                <Button
                  key={r.id}
                  size="sm"
                  variant={r.id === activeRunId ? 'primary' : 'ghost'}
                  aria-pressed={r.id === activeRunId}
                  onClick={() => setSelectedRunId(r.id)}
                >
                  {LENS_LABEL[r.lens] ?? words(r.lens)} · {r.scenes_completed}/
                  {plural(r.scene_count, 'scene')} ({STATUS_LABEL[r.status] ?? words(r.status)})
                </Button>
              ))}
            </div>
          </section>

          {detail && (
            <div className="stack">
              <section className="card stack tight" aria-labelledby="beta-summary-heading">
                <div className="row spread">
                  <h2 id="beta-summary-heading">Reading verdict &amp; reveal check</h2>
                  <div className="actions">
                    <Badge
                      tone={
                        detail.run.status === 'completed'
                          ? 'ok'
                          : detail.run.status === 'failed'
                            ? 'warn'
                            : 'neutral'
                      }
                    >
                      {STATUS_LABEL[detail.run.status] ?? words(detail.run.status)} (
                      {detail.run.scenes_completed}/{detail.run.scene_count})
                    </Badge>
                    {canWrite && activeIsRunning && detail.run.job_id && (
                      <Button
                        size="sm"
                        variant="ghost"
                        disabled={cancelRun.isPending}
                        onClick={() => cancelRun.mutate(detail.run.job_id as string)}
                      >
                        {cancelRun.isPending ? 'Stopping…' : 'Stop reading'}
                      </Button>
                    )}
                  </div>
                </div>
                <ErrorNotice error={cancelRun.error} prefix="Could not stop reading" />

                {takeaway ? (
                  <div className="stack tight">
                    {takeaway.overall_verdict && <p>{takeaway.overall_verdict}</p>}

                    {takeaway.missed_reveals.length > 0 && (
                      <div className="card quiet stack tight">
                        <h3 className="small">Missed reveals</h3>
                        <ul className="stack tight">
                          {takeaway.missed_reveals.map((item) => (
                            <li key={`${item.fact_or_reveal}:${item.scene_number ?? ''}`}>
                              <strong>{item.fact_or_reveal}</strong>
                              {item.scene_number ? ` (Scene ${item.scene_number})` : ''}:{' '}
                              {item.explanation}
                            </li>
                          ))}
                        </ul>
                      </div>
                    )}

                    {takeaway.telegraphed_twists.length > 0 && (
                      <div className="card quiet stack tight">
                        <h3 className="small">Telegraphed twists (guessed early)</h3>
                        <ul className="stack tight">
                          {takeaway.telegraphed_twists.map((item) => (
                            <li key={`${item.fact_or_reveal}:${item.scene_number ?? ''}`}>
                              <strong>{item.fact_or_reveal}</strong>
                              {item.scene_number ? ` (Scene ${item.scene_number})` : ''}:{' '}
                              {item.explanation}
                            </li>
                          ))}
                        </ul>
                      </div>
                    )}

                    {takeaway.landed_reveals.length > 0 && (
                      <div className="card quiet stack tight">
                        <h3 className="small">Landed reveals</h3>
                        <ul className="stack tight">
                          {takeaway.landed_reveals.map((item) => (
                            <li key={item.fact_or_reveal}>
                              <strong>{item.fact_or_reveal}</strong>: {item.explanation}
                            </li>
                          ))}
                        </ul>
                      </div>
                    )}

                    {takeaway.unintended_confusions.length > 0 && (
                      <div className="card quiet stack tight">
                        <h3 className="small">Unintended confusions</h3>
                        <ul className="stack tight">
                          {takeaway.unintended_confusions.map((line, i) => (
                            <li key={i}>{line}</li>
                          ))}
                        </ul>
                      </div>
                    )}
                  </div>
                ) : (
                  <p className="muted small">
                    {activeIsRunning
                      ? 'Reading scenes in order… the reveal comparison appears once every scene finishes.'
                      : 'No takeaway comparison recorded for this reading.'}
                  </p>
                )}
              </section>

              <section className="card stack tight" aria-labelledby="beta-scenes-heading">
                <h2 id="beta-scenes-heading">Scene-by-scene reactions</h2>
                {(detail.notes ?? []).length === 0 ? (
                  <p className="muted small">No scene reactions saved yet.</p>
                ) : (
                  <div className="stack tight">
                    {(detail.notes ?? []).map((note) => (
                      <article key={note.id} className="card quiet stack tight">
                        <div className="row spread">
                          <div>
                            <strong>
                              Scene {note.scene_number}: {note.scene_title}
                            </strong>{' '}
                            <Badge tone="neutral">Engagement {note.engagement_score}/5</Badge>
                          </div>
                          <Link className="btn sm" to={`${base}/plan/${note.plan_id}/write`}>
                            Open in Studio
                          </Link>
                        </div>
                        <p>{note.summary_reaction}</p>
                        {note.emotional_arc && (
                          <p className="muted small">Emotional beat: {note.emotional_arc}</p>
                        )}
                        {(note.highlights?.length ?? 0) > 0 && (
                          <p className="small">
                            <strong>Highlights:</strong> {note.highlights?.join(' · ')}
                          </p>
                        )}
                        {(note.questions_raised?.length ?? 0) > 0 && (
                          <p className="small">
                            <strong>Questions:</strong> {note.questions_raised?.join(' · ')}
                          </p>
                        )}
                        {(note.predictions?.length ?? 0) > 0 && (
                          <p className="small">
                            <strong>Predictions:</strong> {note.predictions?.join(' · ')}
                          </p>
                        )}
                        {(note.confusion_points?.length ?? 0) > 0 && (
                          <p className="small">
                            <strong>Confusions:</strong> {note.confusion_points?.join(' · ')}
                          </p>
                        )}
                      </article>
                    ))}
                  </div>
                )}
              </section>
            </div>
          )}
        </div>
      )}
    </div>
  )
}
