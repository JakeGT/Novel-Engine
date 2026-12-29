import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api/client'
import { scopedKey, useProject } from '../project'
import { Button, ErrorNotice, Field } from './ui'

/**
 * Compact "Drop ripple note" drawer inside StudioPage (ADR-031, WRT-003).
 * Lets the author leave a note targeting another scene while staying in flow.
 */
export function RippleNoteQuickForm({ originSceneId }: { originSceneId: string }) {
  const { scope } = useProject()
  const client = useQueryClient()
  const base = `/projects/${scope.projectId}`
  const [open, setOpen] = useState(false)
  const [targetSceneId, setTargetSceneId] = useState('')
  const [body, setBody] = useState('')
  const [saved, setSaved] = useState(false)

  const outline = useQuery({
    queryKey: scopedKey(scope, 'plan'),
    queryFn: () => api.outline(scope),
    enabled: open,
  })
  const scenes = (outline.data?.items ?? []).filter((i) => i.kind === 'scene')
  const chosenTarget =
    targetSceneId || scenes.find((s) => s.id !== originSceneId)?.id || originSceneId

  const submit = useMutation({
    mutationFn: () =>
      api.createComment(scope, {
        target_kind: 'scene',
        target_id: chosenTarget,
        body: body.trim(),
        comment_kind: 'ripple',
        origin_target_kind: 'scene',
        origin_target_id: originSceneId,
      }),
    onSuccess: () => {
      setBody('')
      setSaved(true)
      setOpen(false)
      void client.invalidateQueries({ queryKey: scopedKey(scope, 'revision-inbox') })
      void client.invalidateQueries({ queryKey: scopedKey(scope, 'comments') })
    },
  })

  return (
    <section className="stack tight" aria-labelledby="ripple-quick-heading">
      <h2 id="ripple-quick-heading" className="studio-side-title">
        Ripple notes
      </h2>
      <p className="hint">
        Notice something to adjust in another scene? Drop a ripple note without leaving your draft.
      </p>
      <div className="actions">
        <Button
          size="sm"
          variant="ghost"
          aria-expanded={open}
          onClick={() => {
            setOpen((v) => !v)
            setSaved(false)
          }}
        >
          {open ? 'Cancel ripple note' : 'Drop ripple note'}
        </Button>
        <Link className="btn ghost sm" to={`${base}/revision-inbox`}>
          Edit inbox
        </Link>
      </div>
      {saved && (
        <p className="hint" role="status">
          Ripple note saved to your Edit inbox.
        </p>
      )}
      {open && (
        <div className="card quiet stack tight">
          <ErrorNotice error={outline.error} prefix="Could not load scenes" />
          <Field label="Target scene">
            {(props) => (
              <select
                {...props}
                value={chosenTarget}
                onChange={(e) => setTargetSceneId(e.target.value)}
              >
                {scenes.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.title}
                  </option>
                ))}
              </select>
            )}
          </Field>
          <Field label="What needs adjusting there?">
            {(props) => (
              <textarea
                {...props}
                rows={2}
                maxLength={4000}
                value={body}
                placeholder="Remind yourself what to plant or adjust…"
                onChange={(e) => setBody(e.target.value)}
              />
            )}
          </Field>
          <div className="actions">
            <Button
              size="sm"
              variant="primary"
              disabled={!body.trim() || !chosenTarget || submit.isPending}
              onClick={() => submit.mutate()}
            >
              {submit.isPending ? 'Saving…' : 'Save ripple'}
            </Button>
          </div>
          <ErrorNotice error={submit.error} prefix="Could not save ripple note" />
        </div>
      )}
    </section>
  )
}
