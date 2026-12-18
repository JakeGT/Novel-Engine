import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState, type FormEvent } from 'react'
import { api } from '../api/client'
import type { components } from '../api/schema'
import { scopedKey, useProject } from '../project'
import { Badge, Button, ErrorNotice, Field, Loading } from './ui'

type ThemeId = components['schemas']['ThemeId']
type VisualTask = components['schemas']['VisualTask']
type VisualDraft = components['schemas']['VisualDraftModel']

const THEME_OPTIONS: { value: ThemeId; label: string }[] = [
  { value: 'anime-manga', label: 'Anime / Manga' },
  { value: 'western-animation', label: 'Western Animation' },
  { value: 'realism', label: 'Realism' },
  { value: 'painterly', label: 'Painterly' },
]

export function VisualStudioPanel({
  targetKind,
  targetId,
  defaultTask = 'portrait',
}: {
  targetKind: 'entity' | 'scene'
  targetId: string
  defaultTask?: VisualTask
}) {
  const { scope, canWrite } = useProject()
  const qc = useQueryClient()
  const [extraPrompt, setExtraPrompt] = useState('')
  const [includeSecrets, setIncludeSecrets] = useState(false)
  const [checkNotes, setCheckNotes] = useState<Record<string, string[]>>({})
  const draftsKey = scopedKey(scope, 'visual-drafts', targetKind, targetId)

  const style = useQuery({
    queryKey: scopedKey(scope, 'visual-style'),
    queryFn: () => api.getVisualStyle(scope),
  })
  const drafts = useQuery({
    queryKey: draftsKey,
    queryFn: () => api.listVisualDrafts(scope, targetKind, targetId),
  })
  const saveStyle = useMutation({
    mutationFn: (themeId: ThemeId) => api.setVisualStyle(scope, { theme_id: themeId }),
    onSuccess: () => void qc.invalidateQueries({ queryKey: scopedKey(scope, 'visual-style') }),
  })
  const preview = useMutation({
    mutationFn: () =>
      api.previewVisualContext(scope, {
        target_kind: targetKind,
        target_id: targetId,
        task: defaultTask,
        include_secrets: includeSecrets,
        extra_prompt: extraPrompt.trim(),
      }),
  })
  const generate = useMutation({
    mutationFn: () =>
      api.createVisualDrafts(scope, {
        target_kind: targetKind,
        target_id: targetId,
        task: defaultTask,
        count: 1,
        include_secrets: includeSecrets,
        extra_prompt: extraPrompt.trim(),
      }),
    onSuccess: () => void qc.invalidateQueries({ queryKey: draftsKey }),
  })
  const keep = useMutation({
    mutationFn: (draftId: string) => api.keepVisualDraft(scope, draftId),
    onSuccess: () => void qc.invalidateQueries({ queryKey: draftsKey }),
  })
  const discard = useMutation({
    mutationFn: (draftId: string) => api.discardVisualDraft(scope, draftId),
    onSuccess: () => void qc.invalidateQueries({ queryKey: draftsKey }),
  })
  const checkCanon = useMutation({
    mutationFn: (draftId: string) => api.checkVisualDraft(scope, draftId),
    onSuccess: (res, draftId) => {
      const notes = (res.findings ?? []).map((f) => f.claim)
      setCheckNotes((prev) => ({ ...prev, [draftId]: notes.length ? notes : ['Matches story facts.'] }))
    },
  })
  const fixRegion = useMutation({
    mutationFn: (draftId: string) =>
      api.inpaintVisualDraft(scope, draftId, { region: [0.25, 0.25, 0.5, 0.5], extra_prompt: extraPrompt.trim() }),
    onSuccess: () => void qc.invalidateQueries({ queryKey: draftsKey }),
  })

  if (style.isPending || drafts.isPending) return <Loading>Loading pictures…</Loading>
  const items: VisualDraft[] = drafts.data?.items ?? []

  return (
    <div className="stack tight">
      <div className="grid-2">
        <Field label="Visual theme">
          {(props) => (
            <select
              {...props}
              value={style.data?.theme_id ?? 'realism'}
              disabled={!canWrite || saveStyle.isPending}
              onChange={(event) => saveStyle.mutate(event.target.value as ThemeId)}
            >
              {THEME_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          )}
        </Field>
        <Field label="Extra direction (optional)">
          {(props) => (
            <input
              {...props}
              value={extraPrompt}
              placeholder="Soft rain, warm lantern glow"
              onChange={(event) => setExtraPrompt(event.target.value)}
            />
          )}
        </Field>
      </div>
      {canWrite && (
        <label className="small" style={{ display: 'flex', gap: '0.4rem', alignItems: 'center' }}>
          <input
            type="checkbox"
            checked={includeSecrets}
            onChange={(event) => setIncludeSecrets(event.target.checked)}
          />
          Include secret story facts in this picture
        </label>
      )}
      <div className="actions">
        <Button size="sm" variant="ghost" onClick={() => preview.mutate()} disabled={preview.isPending}>
          Preview what will be used
        </Button>
        {canWrite && (
          <Button size="sm" variant="primary" onClick={() => generate.mutate()} disabled={generate.isPending}>
            {generate.isPending ? 'Starting…' : 'Generate draft'}
          </Button>
        )}
      </div>
      <ErrorNotice error={style.error ?? preview.error ?? generate.error ?? keep.error ?? checkCanon.error} prefix="Picture action failed" />
      {preview.data && (
        <div className="notice plain small">
          <strong>Prompt:</strong> {preview.data.prompt}
          {preview.data.secrets_excluded > 0 && (
            <span className="muted"> · {preview.data.secrets_excluded} secret fact(s) kept out.</span>
          )}
          {preview.data.loras_used.length > 0 && (
            <span className="muted"> · {preview.data.loras_used.length} LoRA(s) selected.</span>
          )}
          {preview.data.composition_slots.length > 0 && (
            <div className="muted">
              Slots: {preview.data.composition_slots.map((s) => `${String(s.slot)} (${String(s.conditioning_mode)})`).join(', ')}
            </div>
          )}
        </div>
      )}
      {items.length > 0 && (
        <ul className="rows" aria-label="Generated picture drafts">
          {items.map((draft) => (
            <li key={draft.id} className="row" style={{ alignItems: 'flex-start', flexWrap: 'wrap' }}>
              <span className="grow stack tight">
                <span>
                  <Badge>{draft.status}</Badge> <span className="small muted">{draft.theme_id} · {draft.task}</span>
                </span>
                <span className="small">{draft.prompt_text}</span>
                {checkNotes[draft.id]?.map((line, i) => (
                  <span className="small muted" key={i}>
                    Check: {line}
                  </span>
                ))}
              </span>
              {canWrite && draft.status === 'ready' && (
                <div className="actions">
                  <Button size="sm" variant="primary" onClick={() => keep.mutate(draft.id)}>
                    Keep
                  </Button>
                  <Button size="sm" variant="ghost" onClick={() => checkCanon.mutate(draft.id)}>
                    Check against canon
                  </Button>
                  <Button size="sm" variant="ghost" onClick={() => fixRegion.mutate(draft.id)}>
                    Fix region
                  </Button>
                  <Button size="sm" variant="ghost" onClick={() => discard.mutate(draft.id)}>
                    Discard
                  </Button>
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

export function VisualStudioDrawer({
  targetKind,
  targetId,
  defaultTask,
}: {
  targetKind: 'entity' | 'scene'
  targetId: string
  defaultTask?: VisualTask
}) {
  const [open, setOpen] = useState(false)
  if (!open) {
    return (
      <Button size="sm" variant="ghost" onClick={() => setOpen(true)}>
        Generate picture
      </Button>
    )
  }
  return (
    <section className="card stack tight" aria-label="Picture drafts">
      <div className="actions" style={{ justifyContent: 'space-between' }}>
        <strong>Generate picture</strong>
        <Button size="sm" variant="ghost" onClick={() => setOpen(false)}>
          Close
        </Button>
      </div>
      <VisualStudioPanel targetKind={targetKind} targetId={targetId} defaultTask={defaultTask} />
    </section>
  )
}

export function WorkspaceGpuCard({ workspaceId }: { workspaceId: string }) {
  const [open, setOpen] = useState(false)
  const [baseUrl, setBaseUrl] = useState('')
  const [token, setToken] = useState('')
  const [enabled, setEnabled] = useState(false)
  const [allowCustom, setAllowCustom] = useState(false)
  const [saved, setSaved] = useState(false)
  const query = useQuery({
    queryKey: ['workspace-gpu', workspaceId],
    queryFn: async () => {
      const res = await api.getWorkspaceGpuEndpoint(workspaceId)
      setBaseUrl(res.base_url)
      setEnabled(res.enabled)
      setAllowCustom(res.allow_custom_workflows)
      return res
    },
    enabled: open,
  })
  const save = useMutation({
    mutationFn: () =>
      api.putWorkspaceGpuEndpoint(workspaceId, {
        base_url: baseUrl.trim(),
        enabled,
        allow_custom_workflows: allowCustom,
        ...(token.trim() ? { bearer_token: token.trim() } : {}),
      }),
    onSuccess: () => {
      setToken('')
      setSaved(true)
    },
  })

  if (!open) {
    return (
      <div>
        <Button size="sm" variant="ghost" onClick={() => setOpen(true)}>
          Set up picture server
        </Button>
      </div>
    )
  }
  const onSubmit = (event: FormEvent) => {
    event.preventDefault()
    setSaved(false)
    save.mutate()
  }
  return (
    <section className="card stack tight" aria-label="Workspace picture server">
      <div className="actions" style={{ justifyContent: 'space-between' }}>
        <h2>Picture server (GPU)</h2>
        <Button size="sm" variant="ghost" onClick={() => setOpen(false)}>
          Close
        </Button>
      </div>
      {query.isPending && <Loading>Loading…</Loading>}
      <form className="stack tight" onSubmit={onSubmit}>
        <Field label="Server address">
          {(props) => <input {...props} value={baseUrl} onChange={(e) => setBaseUrl(e.target.value)} />}
        </Field>
        <Field label="Access token (optional)">
          {(props) => <input {...props} type="password" value={token} onChange={(e) => setToken(e.target.value)} />}
        </Field>
        <label className="small">
          <input type="checkbox" checked={enabled} onChange={(e) => setEnabled(e.target.checked)} /> Use this workspace server
        </label>
        <label className="small">
          <input type="checkbox" checked={allowCustom} onChange={(e) => setAllowCustom(e.target.checked)} /> Allow custom workflows on this server
        </label>
        <ErrorNotice error={save.error} prefix="Could not save server" />
        {saved && <p className="notice ok small" role="status">Saved.</p>}
        <div className="actions">
          <Button size="sm" variant="primary" type="submit" disabled={save.isPending}>
            Save
          </Button>
        </div>
      </form>
    </section>
  )
}

export function SiteGpuCard() {
  const [open, setOpen] = useState(false)
  const [baseUrl, setBaseUrl] = useState('')
  const [token, setToken] = useState('')
  const [dailyImages, setDailyImages] = useState(50)
  const [dailyLoras, setDailyLoras] = useState(2)
  const [enabled, setEnabled] = useState(false)
  const [saved, setSaved] = useState(false)
  const query = useQuery({
    queryKey: ['site-gpu-setup'],
    queryFn: async () => {
      const res = await api.getSiteGpuSetup()
      setBaseUrl(res.base_url)
      setEnabled(res.enabled)
      setDailyImages(res.daily_image_quota)
      setDailyLoras(res.daily_lora_quota)
      return res
    },
    enabled: open,
  })
  const save = useMutation({
    mutationFn: () =>
      api.putSiteGpuSetup({
        base_url: baseUrl.trim(),
        enabled,
        daily_image_quota: dailyImages,
        daily_lora_quota: dailyLoras,
        ...(token.trim() ? { bearer_token: token.trim() } : {}),
      }),
    onSuccess: () => {
      setToken('')
      setSaved(true)
    },
  })

  if (!open) {
    return (
      <div>
        <Button size="sm" variant="ghost" onClick={() => setOpen(true)}>
          Set up site picture server
        </Button>
      </div>
    )
  }
  const onSubmit = (event: FormEvent) => {
    event.preventDefault()
    setSaved(false)
    save.mutate()
  }
  return (
    <section className="card stack tight" aria-label="Site picture server">
      <div className="actions" style={{ justifyContent: 'space-between' }}>
        <h2>Shared picture server (GPU)</h2>
        <Button size="sm" variant="ghost" onClick={() => setOpen(false)}>
          Close
        </Button>
      </div>
      {query.isPending && <Loading>Loading…</Loading>}
      <form className="stack tight" onSubmit={onSubmit}>
        <Field label="Server address">
          {(props) => <input {...props} value={baseUrl} onChange={(e) => setBaseUrl(e.target.value)} />}
        </Field>
        <div className="grid-2">
          <Field label="Daily images per workspace">
            {(props) => (
              <input
                {...props}
                type="number"
                min={0}
                value={dailyImages}
                onChange={(e) => setDailyImages(Number(e.target.value) || 0)}
              />
            )}
          </Field>
          <Field label="Daily LoRAs per workspace">
            {(props) => (
              <input
                {...props}
                type="number"
                min={0}
                value={dailyLoras}
                onChange={(e) => setDailyLoras(Number(e.target.value) || 0)}
              />
            )}
          </Field>
        </div>
        <Field label="Access token (optional)">
          {(props) => <input {...props} type="password" value={token} onChange={(e) => setToken(e.target.value)} />}
        </Field>
        <label className="small">
          <input type="checkbox" checked={enabled} onChange={(e) => setEnabled(e.target.checked)} /> Enable shared picture server
        </label>
        <ErrorNotice error={save.error} prefix="Could not save site server" />
        {saved && <p className="notice ok small" role="status">Saved.</p>}
        <div className="actions">
          <Button size="sm" variant="primary" type="submit" disabled={save.isPending}>
            Save
          </Button>
        </div>
      </form>
    </section>
  )
}
