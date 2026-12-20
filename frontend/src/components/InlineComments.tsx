import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import {
  api,
  isApiError,
  type CommentTargetKind,
  type CommentThread,
  type InlinePatch,
} from '../api/client'
import { scopedKey, useProject } from '../project'
import { Button, ErrorNotice } from './ui'

const TARGET_LABEL: Record<CommentTargetKind, string> = {
  scene: 'this scene',
  source_text: 'this text',
  plan_item: 'this plan card',
  entity: 'this entry',
}

function PatchDiffCard({
  patch,
  canWrite,
  onAccept,
  onReject,
  busy,
}: {
  patch: InlinePatch
  canWrite: boolean
  onAccept: () => void
  onReject: () => void
  busy: boolean
}) {
  return (
    <div className="panel stack" style={{ padding: '0.6rem', gap: '0.4rem' }}>
      <p className="small">
        <strong>Suggested edit</strong>
        {patch.reason ? ` — ${patch.reason}` : ''}
      </p>
      <div className="small" style={{ display: 'grid', gap: '0.25rem' }}>
        <p style={{ margin: 0 }}>
          <span className="muted">Before: </span>
          <del>{patch.anchor.quote}</del>
        </p>
        <p style={{ margin: 0 }}>
          <span className="muted">After: </span>
          <ins style={{ textDecoration: 'none', fontWeight: 600 }}>{patch.replacement}</ins>
        </p>
      </div>
      {patch.status === 'proposed' && canWrite && (
        <div className="row" style={{ gap: '0.5rem' }}>
          <Button size="sm" variant="primary" disabled={busy} onClick={onAccept}>
            Accept edit
          </Button>
          <Button size="sm" variant="ghost" disabled={busy} onClick={onReject}>
            Dismiss
          </Button>
        </div>
      )}
      {patch.status !== 'proposed' && (
        <p className="muted small">
          {patch.status === 'accepted'
            ? 'Applied as a new version.'
            : patch.status === 'stale'
              ? 'The passage changed before this edit could apply.'
              : 'Dismissed.'}
        </p>
      )}
    </div>
  )
}

/**
 * Unified inline comments, check findings, and targeted edit suggestions across
 * scenes, texts, plan cards, and entries (ADR-027).
 */
export function InlineComments({
  targetKind,
  targetId,
  targetField = '',
  selectedQuote = '',
  selectedStart,
  selectedEnd,
  onApplied,
}: {
  targetKind: CommentTargetKind
  targetId: string
  targetField?: string
  selectedQuote?: string
  selectedStart?: number
  selectedEnd?: number
  onApplied?: () => void
}) {
  const { scope, canWrite } = useProject()
  const client = useQueryClient()
  const [body, setBody] = useState('')
  const [replyText, setReplyText] = useState<Record<string, string>>({})
  const key = scopedKey(scope, 'comments', targetKind, targetId)

  const threads = useQuery({
    queryKey: key,
    queryFn: () => api.listComments(scope, targetKind, targetId),
    enabled: Boolean(targetId),
  })

  const refresh = async () => {
    await client.invalidateQueries({ queryKey: key })
  }

  const create = useMutation({
    mutationFn: () =>
      api.createComment(scope, {
        target_kind: targetKind,
        target_id: targetId,
        target_field: targetField,
        body: body.trim(),
        quote: selectedQuote,
        start: selectedStart ?? null,
        end: selectedEnd ?? null,
      }),
    onSuccess: async () => {
      setBody('')
      await refresh()
    },
  })

  const reply = useMutation({
    mutationFn: ({ commentId, text }: { commentId: string; text: string }) =>
      api.replyComment(scope, commentId, text),
    onSuccess: async (_, vars) => {
      setReplyText((prev) => ({ ...prev, [vars.commentId]: '' }))
      await refresh()
    },
  })

  const ask = useMutation({
    mutationFn: ({ commentId, mode }: { commentId: string; mode: 'reply' | 'patch' | 'story_change' }) =>
      api.askComment(scope, commentId, mode),
    onSuccess: refresh,
  })

  const toggleStatus = useMutation({
    mutationFn: ({ commentId, resolve }: { commentId: string; resolve: boolean }) =>
      resolve ? api.resolveComment(scope, commentId) : api.reopenComment(scope, commentId),
    onSuccess: refresh,
  })

  const accept = useMutation({
    mutationFn: (patchId: string) => api.acceptPatch(scope, patchId),
    onSuccess: async () => {
      await refresh()
      onApplied?.()
    },
  })

  const reject = useMutation({
    mutationFn: (patchId: string) => api.rejectPatch(scope, patchId),
    onSuccess: refresh,
  })

  const items: CommentThread[] = threads.data?.items ?? []

  return (
    <section className="card stack" aria-label="Notes and comments" style={{ gap: '0.75rem' }}>
      <div className="card-head">
        <h2>Comments</h2>
      </div>
      {canWrite && (
        <form
          className="stack"
          style={{ gap: '0.5rem' }}
          onSubmit={(event) => {
            event.preventDefault()
            if (body.trim()) create.mutate()
          }}
        >
          {selectedQuote && (
            <p className="muted small">
              On: “{selectedQuote.slice(0, 140)}
              {selectedQuote.length > 140 ? '…' : ''}”
            </p>
          )}
          <label className="sr-only" htmlFor={`cmt-${targetKind}-${targetId}`}>
            Add a comment on {TARGET_LABEL[targetKind]}
          </label>
          <textarea
            id={`cmt-${targetKind}-${targetId}`}
            rows={2}
            placeholder={`Add a note on ${TARGET_LABEL[targetKind]}…`}
            value={body}
            onChange={(event) => setBody(event.target.value)}
          />
          <div className="actions">
            <Button type="submit" size="sm" variant="primary" disabled={!body.trim() || create.isPending}>
              Add comment
            </Button>
          </div>
          <ErrorNotice error={create.error} prefix="Could not save comment" />
        </form>
      )}

      {threads.isPending && <p className="muted small">Loading comments…</p>}
      <ErrorNotice error={threads.error} prefix="Could not load comments" />
      <ErrorNotice error={accept.error ?? reject.error} prefix="Could not update edit" />
      <ErrorNotice error={reply.error ?? toggleStatus.error} prefix="Could not update comment" />
      {ask.error && isApiError(ask.error, 'not_confirmed') ? (
        <p className="hint" role="status">
          Not sent, as you chose. Nothing was spent.
        </p>
      ) : (
        <ErrorNotice error={ask.error} prefix="Could not ask the assistant" />
      )}

      {items.length === 0 && !threads.isPending && (
        <p className="muted small">No comments yet.</p>
      )}

      {items.map((thread) => {
        const c = thread.comment
        const draftReply = replyText[c.id] ?? ''
        return (
          <article key={c.id} className="panel stack" style={{ padding: '0.75rem', gap: '0.5rem' }}>
            <div className="row spread" style={{ alignItems: 'baseline', gap: '0.5rem' }}>
              <strong className="small">
                {thread.read_only_finding
                  ? 'Check note'
                  : c.author_kind === 'assistant'
                    ? 'Assistant'
                    : 'Your note'}
              </strong>
              <span className="muted small">
                {thread.orphaned
                  ? 'Passage moved'
                  : c.status === 'resolved'
                    ? 'Resolved'
                    : 'Open'}
              </span>
            </div>
            {c.anchor.quote && (
              <blockquote className="muted small" style={{ margin: 0, paddingLeft: '0.6rem', borderLeft: '2px solid currentColor' }}>
                {c.anchor.quote}
              </blockquote>
            )}
            <p style={{ margin: 0 }}>{c.body}</p>

            {(thread.replies ?? []).map((r) => (
              <div key={r.id} className="small" style={{ paddingLeft: '0.75rem', borderLeft: '2px solid var(--line)' }}>
                <strong>{r.author_kind === 'assistant' ? 'Assistant' : 'You'}:</strong> {r.body}
              </div>
            ))}

            {(thread.patches ?? []).map((patch) => (
              <PatchDiffCard
                key={patch.id}
                patch={patch}
                canWrite={canWrite}
                busy={accept.isPending || reject.isPending}
                onAccept={() => accept.mutate(patch.id)}
                onReject={() => reject.mutate(patch.id)}
              />
            ))}

            {canWrite && !thread.read_only_finding && (
              <div className="stack" style={{ gap: '0.4rem' }}>
                <div className="row" style={{ gap: '0.4rem', flexWrap: 'wrap' }}>
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={ask.isPending}
                    onClick={() => ask.mutate({ commentId: c.id, mode: 'reply' })}
                  >
                    Ask assistant
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={ask.isPending}
                    onClick={() => ask.mutate({ commentId: c.id, mode: 'patch' })}
                  >
                    Suggest edit
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={toggleStatus.isPending}
                    onClick={() => toggleStatus.mutate({ commentId: c.id, resolve: c.status === 'open' })}
                  >
                    {c.status === 'open' ? 'Resolve' : 'Reopen'}
                  </Button>
                </div>
                <form
                  className="row"
                  style={{ gap: '0.4rem' }}
                  onSubmit={(event) => {
                    event.preventDefault()
                    if (draftReply.trim() && !reply.isPending) {
                      reply.mutate({ commentId: c.id, text: draftReply.trim() })
                    }
                  }}
                >
                  <label className="sr-only" htmlFor={`rpl-${c.id}`}>
                    Reply to comment
                  </label>
                  <input
                    id={`rpl-${c.id}`}
                    type="text"
                    placeholder="Write a reply…"
                    value={draftReply}
                    onChange={(event) => setReplyText((prev) => ({ ...prev, [c.id]: event.target.value }))}
                  />
                  <Button
                    type="submit"
                    size="sm"
                    disabled={!draftReply.trim() || reply.isPending}
                  >
                    Reply
                  </Button>
                </form>
              </div>
            )}
          </article>
        )
      })}
    </section>
  )
}

/** Lazy toggle wrapper so pages fetch comment threads only when opened. */
export function CommentsDrawer({
  targetKind,
  targetId,
  targetField = '',
  selectedQuote = '',
  selectedStart,
  selectedEnd,
  onApplied,
}: {
  targetKind: CommentTargetKind
  targetId: string
  targetField?: string
  selectedQuote?: string
  selectedStart?: number
  selectedEnd?: number
  onApplied?: () => void
}) {
  const [open, setOpen] = useState(false)
  return (
    <div className="stack" style={{ gap: '0.5rem' }}>
      <div>
        <Button size="sm" variant="ghost" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
          {open ? 'Hide comments' : 'Comments'}
        </Button>
      </div>
      {open && (
        <InlineComments
          targetKind={targetKind}
          targetId={targetId}
          targetField={targetField}
          selectedQuote={selectedQuote}
          selectedStart={selectedStart}
          selectedEnd={selectedEnd}
          onApplied={onApplied}
        />
      )}
    </div>
  )
}
