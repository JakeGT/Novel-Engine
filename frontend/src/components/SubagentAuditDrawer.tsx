import { useMutation } from '@tanstack/react-query'
import { useState } from 'react'
import { api } from '../api/client'
import type { components } from '../api/schema'
import { useProject } from '../project'
import { Button, ErrorNotice } from './ui'

type BundlePlan = components['schemas']['ReviewBundlePlanModel']

/** Lazy button + panel to preview deterministic review bundles and run parallel subagent checks. */
export function SubagentAuditDrawer({ sceneIds }: { sceneIds?: string[] }) {
  const { scope, canWrite } = useProject()
  const [open, setOpen] = useState(false)
  const [plan, setPlan] = useState<BundlePlan | null>(null)
  const [startedJob, setStartedJob] = useState<string | null>(null)

  const preview = useMutation({
    mutationFn: () => api.previewAuditBundles(scope, sceneIds ? { scene_ids: sceneIds } : {}),
    onSuccess: (res) => setPlan(res),
  })
  const start = useMutation({
    mutationFn: () =>
      api.startSubagentAudit(scope, {
        ...(sceneIds ? { scene_ids: sceneIds } : {}),
        post_inline_comments: true,
      }),
    onSuccess: (res) => setStartedJob(res.job_id),
  })

  if (!open) {
    return (
      <Button
        size="sm"
        variant="ghost"
        onClick={() => {
          setOpen(true)
          preview.mutate()
        }}
      >
        Preview deep subagent check
      </Button>
    )
  }

  return (
    <section className="card stack tight" aria-label="Deep subagent check">
      <div className="actions" style={{ justifyContent: 'space-between' }}>
        <strong>Deep subagent check</strong>
        <Button size="sm" variant="ghost" onClick={() => setOpen(false)}>
          Close
        </Button>
      </div>
      <p className="muted small">
        Bundles are grouped locally before any model is called. Candidate notes are double-checked
        by an independent skeptic pass before they appear beside each scene.
      </p>
      <ErrorNotice error={preview.error} prefix="Could not preview bundles" />
      <ErrorNotice error={start.error} prefix="Could not start deep check" />
      {plan && (
        <>
          <p className="small">
            {plan.units.length} bundle{plan.units.length === 1 ? '' : 's'} covering{' '}
            {plan.scenes_covered.length} scene{plan.scenes_covered.length === 1 ? '' : 's'} (~
            {plan.total_estimated_tokens.toLocaleString('en-GB')} tokens estimated).
          </p>
          {plan.fallback_notes.map((note, idx) => (
            <p className="notice warn small" key={idx}>
              {note}
            </p>
          ))}
          {canWrite && !startedJob && plan.units.length > 0 && (
            <div className="actions">
              <Button size="sm" variant="primary" disabled={start.isPending} onClick={() => start.mutate()}>
                {start.isPending ? 'Starting…' : 'Run parallel check'}
              </Button>
            </div>
          )}
        </>
      )}
      {startedJob && (
        <p className="notice ok small" role="status">
          Parallel check started. Surviving notes will appear in each scene’s comment sidebar once
          finished.
        </p>
      )}
    </section>
  )
}
