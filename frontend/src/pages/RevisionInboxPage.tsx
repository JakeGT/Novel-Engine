import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { Link } from 'react-router-dom'
import { api, type CommentInboxItem } from '../api/client'
import { Badge, Button, EmptyState, ErrorNotice, Field, Loading } from '../components/ui'
import { plural } from '../lib/words'
import { scopedKey, useProject } from '../project'

type KindTab = 'all' | 'tk' | 'ripple' | 'comment'
type StatusTab = 'open' | 'resolved' | 'all'

/**
 * Book-wide Edit Inbox uniting [TK] placeholders, cross-scene Ripple Notes,
 * and open inline comments in reading order (ADR-031, WRT-003).
 */
export function RevisionInboxPage() {
  const { scope, canWrite } = useProject()
  const client = useQueryClient()
  const base = `/projects/${scope.projectId}`

  const [kind, setKind] = useState<KindTab>('all')
  const [statusFilter, setStatusFilter] = useState<StatusTab>('open')
  const [composeOpen, setComposeOpen] = useState(false)
  const [targetSceneId, setTargetSceneId] = useState('')
  const [originSceneId, setOriginSceneId] = useState('')
  const [rippleBody, setRippleBody] = useState('')

  const inboxQuery = useQuery({
    queryKey: scopedKey(scope, 'revision-inbox', statusFilter, kind),
    queryFn: () => api.revisionInbox(scope, { status: statusFilter, kind }),
    placeholderData: keepPreviousData,
  })
  const outlineQuery = useQuery({
    queryKey: scopedKey(scope, 'plan'),
    queryFn: () => api.outline(scope),
  })

  const scenes = (outlineQuery.data?.items ?? []).filter((item) => item.kind === 'scene')

  const invalidate = () => {
    void client.invalidateQueries({ queryKey: scopedKey(scope, 'revision-inbox') })
    void client.invalidateQueries({ queryKey: scopedKey(scope, 'comments') })
  }

  const createRipple = useMutation({
    mutationFn: () =>
      api.createComment(scope, {
        target_kind: 'scene',
        target_id: targetSceneId || scenes[0]?.id || '',
        body: rippleBody.trim(),
        comment_kind: 'ripple',
        origin_target_kind: originSceneId ? 'scene' : null,
        origin_target_id: originSceneId || null,
      }),
    onSuccess: () => {
      setRippleBody('')
      setComposeOpen(false)
      invalidate()
    },
  })

  const toggleStatus = useMutation({
    mutationFn: (item: CommentInboxItem) =>
      item.status === 'resolved'
        ? api.reopenComment(scope, item.id)
        : api.resolveComment(scope, item.id),
    onSuccess: invalidate,
  })

  const data = inboxQuery.data
  const tkMarkers = data?.tk_markers ?? []
  const rippleNotes = data?.ripple_notes ?? []
  const commentItems = data?.comments ?? []
  const totalOpen =
    (data?.tk_count ?? 0) + (data?.open_ripple_count ?? 0) + (data?.open_comment_count ?? 0)

  const linkForComment = (item: CommentInboxItem): string => {
    if (item.target_kind === 'scene') {
      const at = item.end > item.start ? `?at=${item.start}-${item.end}` : ''
      return `${base}/plan/${item.target_id}/write${at}`
    }
    if (item.target_kind === 'plan_item') return `${base}/plan`
    if (item.target_kind === 'source_text') return `${base}/texts/${item.target_id}`
    return `${base}/entries/${item.target_id}`
  }

  return (
    <div className="stack">
      <header className="page-head">
        <div>
          <h1>Edit inbox</h1>
          <p className="lede">
            Every unfinished <code>[TK]</code> placeholder, cross-scene ripple note, and open
            margin comment across your manuscript in reading order.
          </p>
        </div>
        {canWrite && scenes.length > 0 && (
          <Button
            variant="primary"
            icon="plus"
            aria-expanded={composeOpen}
            onClick={() => setComposeOpen((v) => !v)}
          >
            {composeOpen ? 'Cancel ripple note' : 'New ripple note'}
          </Button>
        )}
      </header>

      <ErrorNotice error={inboxQuery.error} prefix="Could not load edit inbox" />
      <ErrorNotice error={outlineQuery.error} prefix="Could not load story scenes" />
      <ErrorNotice error={toggleStatus.error} prefix="Could not update note status" />

      {composeOpen && (
        <section className="card stack tight" aria-label="Drop a ripple note">
          <h2>Add a ripple note to another scene</h2>
          <p className="hint">
            Record a downstream or upstream adjustment you noticed while drafting so you do not lose
            flow.
          </p>
          <div className="grid-2">
            <Field label="Scene to update">
              {(props) => (
                <select
                  {...props}
                  value={targetSceneId || scenes[0]?.id || ''}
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
            <Field label="Triggered while writing (optional)">
              {(props) => (
                <select
                  {...props}
                  value={originSceneId}
                  onChange={(e) => setOriginSceneId(e.target.value)}
                >
                  <option value="">None</option>
                  {scenes.map((s) => (
                    <option key={s.id} value={s.id}>
                      {s.title}
                    </option>
                  ))}
                </select>
              )}
            </Field>
          </div>
          <Field label="What needs to change there?">
            {(props) => (
              <textarea
                {...props}
                rows={3}
                maxLength={4000}
                value={rippleBody}
                placeholder="Example: Plant the brass cellar key earlier so the later escape feels earned."
                onChange={(e) => setRippleBody(e.target.value)}
              />
            )}
          </Field>
          <div className="actions">
            <Button
              variant="primary"
              size="sm"
              disabled={!rippleBody.trim() || createRipple.isPending}
              onClick={() => createRipple.mutate()}
            >
              {createRipple.isPending ? 'Saving…' : 'Save ripple note'}
            </Button>
            <ErrorNotice error={createRipple.error} prefix="Could not save ripple note" />
          </div>
        </section>
      )}

      <div className="row spread">
        <div className="actions" role="group" aria-label="Filter by item type">
          {(
            [
              ['all', `All (${totalOpen})`],
              ['tk', `[TK] placeholders (${data?.tk_count ?? 0})`],
              ['ripple', `Ripples (${data?.open_ripple_count ?? 0})`],
              ['comment', `Comments (${data?.open_comment_count ?? 0})`],
            ] as const
          ).map(([tab, label]) => (
            <Button
              key={tab}
              size="sm"
              variant={kind === tab ? 'primary' : 'ghost'}
              aria-pressed={kind === tab}
              onClick={() => setKind(tab)}
            >
              {label}
            </Button>
          ))}
        </div>
        <div className="actions" role="group" aria-label="Filter by status">
          {(
            [
              ['open', 'Open'],
              ['resolved', `Resolved (${data?.resolved_count ?? 0})`],
              ['all', 'All statuses'],
            ] as const
          ).map(([tab, label]) => (
            <Button
              key={tab}
              size="sm"
              variant={statusFilter === tab ? 'primary' : 'ghost'}
              aria-pressed={statusFilter === tab}
              onClick={() => setStatusFilter(tab)}
            >
              {label}
            </Button>
          ))}
        </div>
      </div>

      {inboxQuery.isLoading ? (
        <Loading>Scanning your manuscript…</Loading>
      ) : data && tkMarkers.length === 0 && rippleNotes.length === 0 && commentItems.length === 0 ? (
        <EmptyState icon="check" title="Nothing waiting in this view">
          Your manuscript has no matching placeholders, ripple notes, or margin comments right now.
        </EmptyState>
      ) : (
        <div className="stack">
          {tkMarkers.length > 0 && (
            <section className="card stack tight" aria-labelledby="tk-section-heading">
              <h2 id="tk-section-heading">[TK] placeholders</h2>
              <ul className="stack tight">
                {tkMarkers.map((tk) => (
                  <li key={tk.id} className="card quiet stack tight">
                    <div className="row spread">
                      <div>
                        <Badge tone="warn">Scene {tk.scene_number}</Badge>{' '}
                        <strong>{tk.scene_title}</strong>{' '}
                        <span className="muted small">line {tk.line_number}</span>
                      </div>
                      <Link
                        className="btn sm"
                        to={`${base}/plan/${tk.plan_id}/write?at=${tk.start}-${tk.end}`}
                      >
                        Jump to passage
                      </Link>
                    </div>
                    <p>
                      <code>{tk.raw}</code>
                      {tk.note ? ` — ${tk.note}` : ''}
                    </p>
                    <p className="muted small">{tk.snippet}</p>
                  </li>
                ))}
              </ul>
            </section>
          )}

          {rippleNotes.length > 0 && (
            <section className="card stack tight" aria-labelledby="ripple-section-heading">
              <h2 id="ripple-section-heading">Ripple notes</h2>
              <ul className="stack tight">
                {rippleNotes.map((item) => (
                  <li key={item.id} className="card quiet stack tight">
                    <div className="row spread">
                      <div>
                        <Badge tone={item.status === 'resolved' ? 'ok' : 'warn'}>
                          {item.status === 'resolved' ? 'Resolved' : 'Ripple'}
                        </Badge>{' '}
                        <strong>
                          {item.scene_number ? `Scene ${item.scene_number}: ` : ''}
                          {item.target_label}
                        </strong>
                        {item.origin_label && (
                          <span className="muted small"> · from {item.origin_label}</span>
                        )}
                      </div>
                      <div className="actions">
                        <Link className="btn sm" to={linkForComment(item)}>
                          Open target
                        </Link>
                        {canWrite && (
                          <Button
                            size="sm"
                            variant="ghost"
                            disabled={toggleStatus.isPending}
                            onClick={() => toggleStatus.mutate(item)}
                          >
                            {item.status === 'resolved' ? 'Reopen' : 'Resolve'}
                          </Button>
                        )}
                      </div>
                    </div>
                    <p>{item.body}</p>
                    {item.quote && <p className="muted small">“{item.quote}”</p>}
                  </li>
                ))}
              </ul>
            </section>
          )}

          {commentItems.length > 0 && (
            <section className="card stack tight" aria-labelledby="comments-section-heading">
              <h2 id="comments-section-heading">Margin comments</h2>
              <ul className="stack tight">
                {commentItems.map((item) => (
                  <li key={item.id} className="card quiet stack tight">
                    <div className="row spread">
                      <div>
                        <Badge tone={item.status === 'resolved' ? 'ok' : 'neutral'}>
                          {item.status === 'resolved' ? 'Resolved' : 'Comment'}
                        </Badge>{' '}
                        <strong>
                          {item.scene_number ? `Scene ${item.scene_number}: ` : ''}
                          {item.target_label}
                        </strong>
                        {(item.reply_count ?? 0) > 0 && (
                          <span className="muted small">
                            {' '}
                            · {plural(item.reply_count, 'reply', 'replies')}
                          </span>
                        )}
                      </div>
                      <div className="actions">
                        <Link className="btn sm" to={linkForComment(item)}>
                          Open
                        </Link>
                        {canWrite && (
                          <Button
                            size="sm"
                            variant="ghost"
                            disabled={toggleStatus.isPending}
                            onClick={() => toggleStatus.mutate(item)}
                          >
                            {item.status === 'resolved' ? 'Reopen' : 'Resolve'}
                          </Button>
                        )}
                      </div>
                    </div>
                    <p>{item.body}</p>
                    {item.quote && <p className="muted small">“{item.quote}”</p>}
                  </li>
                ))}
              </ul>
            </section>
          )}
        </div>
      )}
    </div>
  )
}
