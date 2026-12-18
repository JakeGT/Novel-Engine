import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api, type AgentRunDetail, type AgentRunEvent, type AgentRunSummary } from '../api/client'
import { timeAgo } from '../lib/time'
import { plural } from '../lib/words'
import { scopedKey, useProject } from '../project'

const STATUS_WORDS: Record<string, string> = {
  queued: 'Waiting to start',
  running: 'Working',
  succeeded: 'Finished',
  stopped_budget: 'Stopped at limit',
  stopped_no_progress: 'Stopped without progress',
  cancelled: 'Stopped',
  failed: 'Could not finish',
}

const OUTCOME_WORDS: Record<string, string> = {
  ok: 'Done',
  refused: 'Held back',
  error: 'Problem',
  dropped: 'Dropped',
  kept: 'Kept',
  stopped: 'Stopped',
}

function StepRow({ step }: { step: AgentRunEvent }) {
  return (
    <li className="row spread small" style={{ gap: '0.75rem', alignItems: 'baseline' }}>
      <span>{step.label}</span>
      <span className="muted">
        {OUTCOME_WORDS[step.outcome] ?? 'Done'}
        {step.duration_ms > 0 ? ` · ${Math.round(step.duration_ms)} ms` : ''}
      </span>
    </li>
  )
}

function RunCard({ run }: { run: AgentRunSummary }) {
  const { scope } = useProject()
  const [open, setOpen] = useState(false)
  const detail = useQuery({
    queryKey: scopedKey(scope, 'agent-run', run.id),
    queryFn: () => api.getAgentRun(scope, run.id),
    enabled: open,
  })
  const data: AgentRunDetail | undefined = detail.data
  const statusLabel = STATUS_WORDS[run.status] ?? 'Finished'
  const totalWords = run.prompt_tokens + run.completion_tokens

  return (
    <div className="panel stack" style={{ padding: '0.75rem' }}>
      <div className="row spread" style={{ gap: '0.75rem', alignItems: 'center' }}>
        <div className="row" style={{ gap: '0.5rem', flexWrap: 'wrap', alignItems: 'center' }}>
          <strong>{statusLabel}</strong>
          <span className="muted small">
            {plural(run.tool_calls_used, 'step')} · {timeAgo(run.created_at)}
          </span>
          {run.web_touched && <span className="badge">Used web research</span>}
        </div>
        <button
          type="button"
          className="link small"
          aria-expanded={open}
          onClick={() => setOpen((was) => !was)}
        >
          {open ? 'Hide steps' : 'Show steps'}
        </button>
      </div>
      {run.summary && <p className="muted small">{run.summary}</p>}
      {open && (
        <div className="stack" style={{ gap: '0.5rem' }}>
          {detail.isPending && <p className="muted small">Loading steps…</p>}
          {detail.isError && <p className="muted small">Could not load steps right now.</p>}
          {data && data.events.length === 0 && <p className="muted small">No steps were recorded.</p>}
          {data && data.events.length > 0 && (
            <ol className="stack" style={{ gap: '0.25rem', listStyle: 'none', padding: 0, margin: 0 }}>
              {data.events.map((step) => (
                <StepRow key={step.seq} step={step} />
              ))}
            </ol>
          )}
          <details className="more">
            <summary className="small muted">Details</summary>
            <p className="small muted">
              Rounds: {run.rounds_used} · Tokens: {totalWords.toLocaleString()}
              {run.error_code ? ` · Code: ${run.error_code}` : ''}
            </p>
          </details>
        </div>
      )}
    </div>
  )
}

/** Collapsible plain-language trace of steps the assistant took (ADR-027). */
export function AgentTrace({ jobId }: { jobId: string | null }) {
  const { scope } = useProject()
  const runs = useQuery({
    queryKey: scopedKey(scope, 'agent-runs', jobId),
    queryFn: () => api.listAgentRuns(scope, jobId ?? undefined, 5),
    enabled: Boolean(jobId),
  })
  const items = runs.data?.items ?? []
  if (!jobId || items.length === 0) return null

  return (
    <section className="stack" aria-label="Steps the assistant took">
      <h3 className="small muted">Steps the assistant took</h3>
      {items.map((run) => (
        <RunCard key={run.id} run={run} />
      ))}
    </section>
  )
}
