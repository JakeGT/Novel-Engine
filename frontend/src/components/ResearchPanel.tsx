import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { api, type ResearchHit, type ResearchNote } from '../api/client'
import { safeExternalHref } from '../lib/urls'
import { scopedKey, useProject } from '../project'
import { Button, ErrorNotice } from './ui'

function CitationTitle({ url, title }: { url: string; title: string }) {
  const safeUrl = safeExternalHref(url)
  if (safeUrl) {
    return (
      <a href={safeUrl} target="_blank" rel="noreferrer noopener" className="small">
        <strong>{title || url}</strong>
      </a>
    )
  }
  return <strong className="small">{title || url}</strong>
}

/** Opt-in world-building web research drawer and cited notes (ADR-027). */
export function ResearchPanel({
  targetKind,
  targetId,
}: {
  targetKind?: string
  targetId?: string
}) {
  const { scope, canWrite } = useProject()
  const client = useQueryClient()
  const [query, setQuery] = useState('')
  const [hits, setHits] = useState<ResearchHit[]>([])
  const toggleKey = scopedKey(scope, 'research-settings')
  const notesKey = scopedKey(scope, 'research-notes')

  const settings = useQuery({
    queryKey: toggleKey,
    queryFn: () => api.getProjectResearchSettings(scope),
  })
  const notes = useQuery({
    queryKey: notesKey,
    queryFn: () => api.listResearchNotes(scope),
  })

  const toggle = useMutation({
    mutationFn: (enabled: boolean) => api.setProjectResearchSettings(scope, enabled),
    onSuccess: () => void client.invalidateQueries({ queryKey: toggleKey }),
  })

  const search = useMutation({
    mutationFn: () => api.searchResearch(scope, query.trim()),
    onSuccess: (res) => setHits(res.hits),
  })

  const save = useMutation({
    mutationFn: (hit: ResearchHit) =>
      api.saveResearchNote(scope, {
        query: query.trim() || hit.title,
        url: hit.url,
        title: hit.title,
        excerpt: hit.snippet || hit.title,
        provider: hit.provider,
        target_kind: targetKind ?? null,
        target_id: targetId ?? null,
      }),
    onSuccess: () => void client.invalidateQueries({ queryKey: notesKey }),
  })

  const remove = useMutation({
    mutationFn: (noteId: string) => api.deleteResearchNote(scope, noteId),
    onSuccess: () => void client.invalidateQueries({ queryKey: notesKey }),
  })

  const enabled = Boolean(settings.data?.enabled)

  return (
    <section className="card stack stack-md" aria-label="Web research">
      <div className="row spread row-center gap-sm">
        <h2>Research notes</h2>
        {canWrite && (
          <label className="check small">
            <input
              type="checkbox"
              checked={enabled}
              disabled={toggle.isPending}
              onChange={(event) => toggle.mutate(event.target.checked)}
            />
            <span>Allow web research for this story</span>
          </label>
        )}
      </div>

      <p className="muted small">
        Only the short question you type is sent. Anything saved from the web always waits for
        your review before entering the story.
      </p>

      {enabled && canWrite && (
        <form
          className="row gap-sm"
          onSubmit={(event) => {
            event.preventDefault()
            if (query.trim()) search.mutate()
          }}
        >
          <label className="sr-only" htmlFor="research-query">
            Research question
          </label>
          <input
            id="research-query"
            type="text"
            placeholder="e.g. 18th century harbour oil lanterns"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
          />
          <Button type="submit" size="sm" variant="primary" disabled={!query.trim() || search.isPending}>
            Search
          </Button>
        </form>
      )}

      <ErrorNotice
        error={settings.error ?? notes.error ?? toggle.error ?? remove.error}
        prefix="Research action failed"
      />
      <ErrorNotice error={search.error} prefix="Could not search" />
      <ErrorNotice error={save.error} prefix="Could not save note" />

      {hits.length > 0 && (
        <ul className="stack stack-sm list-reset">
          {hits.map((hit, idx) => (
            <li key={`${hit.url}:${idx}`} className="panel panel-sm stack stack-xs">
              <CitationTitle url={hit.url} title={hit.title} />
              <p className="small muted">{hit.snippet}</p>
              {canWrite && (
                <div>
                  <Button size="sm" variant="ghost" disabled={save.isPending} onClick={() => save.mutate(hit)}>
                    Save note
                  </Button>
                </div>
              )}
            </li>
          ))}
        </ul>
      )}

      {(notes.data?.items ?? []).length > 0 && (
        <ul className="stack stack-sm list-reset">
          {(notes.data?.items ?? []).map((note: ResearchNote) => (
            <li key={note.id} className="panel panel-sm stack stack-xs">
              <div className="row spread row-baseline gap-sm">
                <CitationTitle url={note.url} title={note.title} />
                {canWrite && (
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={remove.isPending}
                    onClick={() => remove.mutate(note.id)}
                  >
                    Remove
                  </Button>
                )}
              </div>
              <p className="small">{note.excerpt}</p>
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}

/** Lazy toggle wrapper so pages do not query research routes until opened. */
export function ResearchDrawer({ targetKind, targetId }: { targetKind?: string; targetId?: string }) {
  const [open, setOpen] = useState(false)
  return (
    <div className="stack stack-sm">
      <div>
        <Button size="sm" variant="ghost" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
          {open ? 'Hide research notes' : 'Research notes'}
        </Button>
      </div>
      {open && <ResearchPanel targetKind={targetKind} targetId={targetId} />}
    </div>
  )
}

/** Lazy workspace-level search provider & key setup card for AssistantPage (ADR-027). */
export function WorkspaceResearchCard({ workspaceId }: { workspaceId: string }) {
  const [open, setOpen] = useState(false)
  const client = useQueryClient()
  const [draftProvider, setDraftProvider] = useState<'none' | 'brave' | 'tavily' | 'exa' | 'native' | null>(null)
  const [apiKey, setApiKey] = useState('')
  const [draftAllowNative, setDraftAllowNative] = useState<boolean | null>(null)
  const [savedMsg, setSavedMsg] = useState('')

  const settings = useQuery({
    queryKey: ['workspace-research', workspaceId],
    queryFn: () => api.getWorkspaceResearch(workspaceId),
    enabled: open && Boolean(workspaceId),
  })

  const provider = draftProvider ?? settings.data?.provider ?? 'none'
  const allowNative = draftAllowNative ?? settings.data?.allow_native_search ?? false

  const save = useMutation({
    mutationFn: () =>
      api.setWorkspaceResearch(workspaceId, {
        provider,
        allow_native_search: allowNative,
        api_key: apiKey.trim() || null,
      }),
    onSuccess: async () => {
      setApiKey('')
      setDraftProvider(null)
      setDraftAllowNative(null)
      setSavedMsg('Saved web research settings.')
      await client.invalidateQueries({ queryKey: ['workspace-research', workspaceId] })
    },
  })

  return (
    <section className="card stack" aria-labelledby="ws-research-heading">
      <div className="row spread row-center gap-sm">
        <div>
          <h2 id="ws-research-heading">Web research</h2>
          <p className="muted small">
            Optional search provider for world-building notes. Stories stay offline unless enabled.
          </p>
        </div>
        <Button size="sm" variant="ghost" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
          {open ? 'Hide setup' : 'Set up web research'}
        </Button>
      </div>
      {open && (
        <form
          className="stack stack-sm"
          onSubmit={(event) => {
            event.preventDefault()
            setSavedMsg('')
            save.mutate()
          }}
        >
          <label className="stack stack-xs">
            <span className="small">Search service</span>
            <select
              value={provider}
              onChange={(event) => {
                setDraftProvider(event.target.value as typeof provider)
                setSavedMsg('')
              }}
            >
              <option value="none">Off</option>
              <option value="brave">Brave Search</option>
              <option value="tavily">Tavily</option>
              <option value="exa">Exa</option>
              <option value="native">Model built-in search</option>
            </select>
          </label>
          {provider !== 'none' && provider !== 'native' && (
            <label className="stack stack-xs">
              <span className="small">
                Search key{settings.data?.has_key ? ` (saved ending in ${settings.data.key_hint})` : ''}
              </span>
              <input
                type="password"
                autoComplete="off"
                value={apiKey}
                placeholder="Paste a new key to save or replace"
                onChange={(event) => {
                  setApiKey(event.target.value)
                  setSavedMsg('')
                }}
              />
            </label>
          )}
          <label className="check small">
            <input
              type="checkbox"
              checked={allowNative}
              onChange={(event) => {
                setDraftAllowNative(event.target.checked)
                setSavedMsg('')
              }}
            />
            <span>Allow model built-in web search when enabled on a story</span>
          </label>
          <ErrorNotice error={settings.error} prefix="Could not load web research settings" />
          <ErrorNotice error={save.error} prefix="Could not save web research settings" />
          {savedMsg && <p className="small muted" role="status">{savedMsg}</p>}
          <div className="actions">
            <Button type="submit" size="sm" variant="primary" disabled={save.isPending}>
              Save settings
            </Button>
          </div>
        </form>
      )}
    </section>
  )
}
