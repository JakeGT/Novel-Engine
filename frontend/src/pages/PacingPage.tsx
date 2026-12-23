import { useMutation, useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { Link } from 'react-router-dom'
import { api, type PlanDriftReport } from '../api/client'
import { Badge, Button, EmptyState, ErrorNotice, Loading } from '../components/ui'
import { scopedKey, useProject } from '../project'

const OUTCOME_LABEL: Record<string, string> = {
  yes: 'Yes',
  no: 'No',
  yes_but: 'Yes, but',
  no_and: 'No, and',
}

/**
 * Deterministic zero-token Book Pacing & Reverse-Outline dashboard with opt-in
 * Plan-vs-Prose Drift check (ADR-031, WRT-004).
 */
export function PacingPage() {
  const { scope, canWrite } = useProject()
  const base = `/projects/${scope.projectId}`
  const [driftReport, setDriftReport] = useState<PlanDriftReport | null>(null)

  const pacingQuery = useQuery({
    queryKey: scopedKey(scope, 'pacing'),
    queryFn: () => api.bookPacing(scope),
  })

  const estimateDrift = useMutation({
    mutationFn: () => api.estimatePlanDrift(scope, {}),
  })

  const runDrift = useMutation({
    mutationFn: () => api.runPlanDrift(scope, {}),
    onSuccess: (report) => setDriftReport(report),
  })

  const data = pacingQuery.data

  return (
    <div className="stack">
      <header className="page-head">
        <div>
          <h1>Pacing &amp; reverse outline</h1>
          <p className="lede">
            Instant zero-token word counts, viewpoint balance, dialogue ratio, and side-by-side
            comparison of your plan against what is on the page.
          </p>
        </div>
        {canWrite && data && data.written_scenes > 0 && (
          <div className="actions">
            <Button
              size="sm"
              variant="ghost"
              disabled={estimateDrift.isPending}
              onClick={() => estimateDrift.mutate()}
            >
              {estimateDrift.isPending ? 'Estimating…' : 'Estimate drift check'}
            </Button>
            <Button
              size="sm"
              icon="spark"
              disabled={runDrift.isPending}
              onClick={() => runDrift.mutate()}
            >
              {runDrift.isPending ? 'Checking drift…' : 'Check plan vs. prose drift'}
            </Button>
          </div>
        )}
      </header>

      <ErrorNotice error={pacingQuery.error} prefix="Could not load pacing report" />
      <ErrorNotice error={estimateDrift.error} prefix="Could not estimate drift check" />
      <ErrorNotice error={runDrift.error} prefix="Could not run plan drift check" />

      {estimateDrift.data && (
        <p className="notice plain" role="status">
          Plan-vs-prose drift check will read {estimateDrift.data.scenes_included} written scenes (~
          {estimateDrift.data.total_tokens.toLocaleString()} tokens).
        </p>
      )}

      {driftReport && (
        <section className="card stack tight" aria-labelledby="plan-drift-heading">
          <div className="row between">
            <h2 id="plan-drift-heading">Plan vs. prose drift report</h2>
            <Badge tone="neutral">{driftReport.scenes_checked} scenes checked</Badge>
          </div>
          <p>{driftReport.summary}</p>
          {(driftReport.findings ?? []).length === 0 ? (
            <p className="muted small">No notable drift found between your plan and written scenes.</p>
          ) : (
            <ul className="stack tight" style={{ listStyle: 'none', padding: 0, margin: 0 }}>
              {(driftReport.findings ?? []).map((f, idx) => (
                <li key={`${f.plan_id}-${idx}`} className="card quiet stack tight">
                  <div className="row between">
                    <strong>
                      Scene {f.scene_number}: {f.scene_title}
                    </strong>
                    <Link className="btn sm" to={`${base}/plan/${f.plan_id}/write`}>
                      Open in Studio
                    </Link>
                  </div>
                  <p style={{ margin: 0 }}>{f.message}</p>
                  {f.suggestion && (
                    <p className="muted small" style={{ margin: 0 }}>
                      Suggestion: {f.suggestion}
                    </p>
                  )}
                </li>
              ))}
            </ul>
          )}
        </section>
      )}

      {pacingQuery.isLoading ? (
        <Loading>Measuring your manuscript…</Loading>
      ) : !data || data.total_scenes === 0 ? (
        <EmptyState icon="layers" title="No planned scenes yet">
          Add scenes in your Story plan and save prose in the Scene Studio to see pacing metrics and
          a live reverse outline.
        </EmptyState>
      ) : (
        <>
          <section className="card" aria-label="Manuscript totals">
            <div
              style={{
                display: 'grid',
                gridTemplateColumns: 'repeat(auto-fit, minmax(140px, 1fr))',
                gap: '1rem',
              }}
            >
              <div>
                <span className="eyebrow">Total words</span>
                <p style={{ fontSize: '1.5rem', fontWeight: 600, margin: '0.2rem 0 0' }}>
                  {data.total_words.toLocaleString()}
                </p>
              </div>
              <div>
                <span className="eyebrow">Scenes written</span>
                <p style={{ fontSize: '1.5rem', fontWeight: 600, margin: '0.2rem 0 0' }}>
                  {data.written_scenes} / {data.total_scenes}
                </p>
              </div>
              <div>
                <span className="eyebrow">Average scene</span>
                <p style={{ fontSize: '1.5rem', fontWeight: 600, margin: '0.2rem 0 0' }}>
                  {data.avg_scene_words.toLocaleString()} words
                </p>
              </div>
              <div>
                <span className="eyebrow">Dialogue share</span>
                <p style={{ fontSize: '1.5rem', fontWeight: 600, margin: '0.2rem 0 0' }}>
                  {Math.round(data.overall_dialogue_share * 100)}%
                </p>
              </div>
              <div>
                <span className="eyebrow">[TK] placeholders</span>
                <p style={{ fontSize: '1.5rem', fontWeight: 600, margin: '0.2rem 0 0' }}>
                  {data.total_tk_markers}
                </p>
              </div>
            </div>
          </section>

          {(data.alerts ?? []).length > 0 && (
            <section className="card stack tight" aria-labelledby="pacing-alerts-heading">
              <h2 id="pacing-alerts-heading">Pacing signals</h2>
              {(data.alerts ?? []).map((al, idx) => (
                <p
                  key={`${al.kind}-${idx}`}
                  className={`notice ${al.severity === 'warn' ? 'warn' : 'plain'}`}
                >
                  {al.message}
                </p>
              ))}
            </section>
          )}

          {(data.pov_balance ?? []).length > 0 && (
            <section className="card stack tight" aria-labelledby="pov-balance-heading">
              <h2 id="pov-balance-heading">Viewpoint balance</h2>
              <div className="stack tight">
                {(data.pov_balance ?? []).map((pov) => {
                  const pct = Math.round(pov.word_share * 100)
                  return (
                    <div key={pov.name} className="stack tight">
                      <div className="row between">
                        <span>
                          <strong>{pov.name}</strong>{' '}
                          <span className="muted small">
                            ({pov.scene_count} scenes · {pov.word_count.toLocaleString()} words ·{' '}
                            {pct}%)
                          </span>
                        </span>
                        {pov.gap_warning && (
                          <Badge tone="warn">Away for {pov.max_gap_scenes} scenes</Badge>
                        )}
                      </div>
                      <div
                        style={{
                          height: '8px',
                          background: 'var(--border)',
                          borderRadius: '4px',
                          overflow: 'hidden',
                        }}
                      >
                        <div
                          style={{
                            width: `${Math.max(2, pct)}%`,
                            height: '100%',
                            background: pov.gap_warning ? 'var(--warn)' : 'var(--accent)',
                          }}
                        />
                      </div>
                    </div>
                  )
                })}
              </div>
            </section>
          )}

          <section className="card stack tight" aria-labelledby="reverse-outline-heading">
            <h2 id="reverse-outline-heading">Reverse outline</h2>
            <div style={{ overflowX: 'auto' }}>
              <table className="data-table" style={{ width: '100%', borderCollapse: 'collapse' }}>
                <thead>
                  <tr>
                    <th style={{ textAlign: 'left', padding: '0.5rem' }}>Scene</th>
                    <th style={{ textAlign: 'left', padding: '0.5rem' }}>Viewpoint</th>
                    <th style={{ textAlign: 'right', padding: '0.5rem' }}>Words</th>
                    <th style={{ textAlign: 'left', padding: '0.5rem' }}>Rhythm</th>
                    <th style={{ textAlign: 'left', padding: '0.5rem' }}>Outcome</th>
                    <th style={{ textAlign: 'left', padding: '0.5rem' }}>Planned</th>
                    <th style={{ textAlign: 'left', padding: '0.5rem' }}>Written reality</th>
                  </tr>
                </thead>
                <tbody>
                  {(data.scenes ?? []).map((scene) => (
                    <tr key={scene.plan_id} style={{ borderTop: '1px solid var(--border)' }}>
                      <td style={{ padding: '0.5rem', verticalAlign: 'top' }}>
                        <Link to={`${base}/plan/${scene.plan_id}/write`}>
                          <strong>
                            {scene.scene_number}. {scene.title}
                          </strong>
                        </Link>
                        {scene.arc_title && (
                          <div className="muted small">{scene.arc_title}</div>
                        )}
                        {(scene.tk_count ?? 0) > 0 && (
                          <Badge tone="warn">{scene.tk_count} [TK]</Badge>
                        )}
                      </td>
                      <td style={{ padding: '0.5rem', verticalAlign: 'top' }}>
                        {scene.pov_name ?? <span className="muted">—</span>}
                      </td>
                      <td style={{ padding: '0.5rem', textAlign: 'right', verticalAlign: 'top' }}>
                        {scene.written ? scene.words.toLocaleString() : '—'}
                      </td>
                      <td style={{ padding: '0.5rem', verticalAlign: 'top' }}>
                        <Badge tone="neutral">{scene.pace_tag}</Badge>
                        {scene.written && (
                          <div className="muted small">
                            {Math.round(scene.dialogue_share * 100)}% dialogue
                          </div>
                        )}
                      </td>
                      <td style={{ padding: '0.5rem', verticalAlign: 'top' }}>
                        {scene.outcome ? (
                          OUTCOME_LABEL[scene.outcome] ?? scene.outcome
                        ) : (
                          <span className="muted">—</span>
                        )}
                      </td>
                      <td style={{ padding: '0.5rem', verticalAlign: 'top', maxWidth: '240px' }}>
                        {scene.planned_summary || scene.planned_goal || (
                          <span className="muted">No plan note</span>
                        )}
                      </td>
                      <td style={{ padding: '0.5rem', verticalAlign: 'top', maxWidth: '260px' }}>
                        {scene.written ? (
                          scene.written_summary
                        ) : (
                          <span className="muted">Not written yet</span>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </>
      )}
    </div>
  )
}
