import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState, type FormEvent } from 'react'
import { api } from '../api/client'
import type { components } from '../api/schema'
import { pollWhile } from '../lib/polling'
import { plural, words } from '../lib/words'
import { scopedKey, useInvalidateProject, useProject } from '../project'
import { ScopedImage } from './ScopedImage'
import { Badge, Button, ErrorNotice, Field, Loading } from './ui'

type ThemeId = components['schemas']['ThemeId']
type VisualTask = components['schemas']['VisualTask']
type VisualDraft = components['schemas']['VisualDraftModel']
type VisualCheckFinding = components['schemas']['VisualCheckFindingModel']

const DEFAULT_INPAINT_REGION: [number, number, number, number] = [0.25, 0.25, 0.5, 0.5]

const THEME_OPTIONS: { value: ThemeId; label: string }[] = [
  { value: 'anime-manga', label: 'Anime / Manga' },
  { value: 'western-animation', label: 'Western Animation' },
  { value: 'realism', label: 'Realism' },
  { value: 'painterly', label: 'Painterly' },
]

const THEME_LABELS: Record<string, string> = Object.fromEntries(
  THEME_OPTIONS.map((opt) => [opt.value, opt.label]),
)

const DRAFT_STATUS_LABELS: Record<string, string> = {
  queued: 'Queued',
  running: 'Generating',
  ready: 'Ready',
  kept: 'Kept',
  discarded: 'Discarded',
  failed: 'Failed',
}

const TASK_LABELS: Record<string, string> = {
  portrait: 'Portrait',
  scene_compose: 'Scene illustration',
  turnaround: 'Turnaround',
  inpaint: 'Region edit',
}

function firstFindingRegion(findings: VisualCheckFinding[] | undefined): [number, number, number, number] {
  for (const finding of findings ?? []) {
    const r = finding.region
    if (Array.isArray(r) && r.length === 4 && r.every((n) => typeof n === 'number' && Number.isFinite(n))) {
      return [r[0], r[1], r[2], r[3]]
    }
  }
  return DEFAULT_INPAINT_REGION
}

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
  const invalidateProject = useInvalidateProject(scope)
  const [extraPrompt, setExtraPrompt] = useState('')
  const [includeSecrets, setIncludeSecrets] = useState(false)
  const [checkResults, setCheckResults] = useState<
    Record<string, { notes: string[]; findings: VisualCheckFinding[] }>
  >({})
  const draftsKey = scopedKey(scope, 'visual-drafts', targetKind, targetId)

  const style = useQuery({
    queryKey: scopedKey(scope, 'visual-style'),
    queryFn: () => api.getVisualStyle(scope),
  })
  const drafts = useQuery({
    queryKey: draftsKey,
    queryFn: () => api.listVisualDrafts(scope, targetKind, targetId),
    refetchInterval: (query) =>
      pollWhile(query, 2500, (data) =>
        (data?.items ?? []).some((d) => d.status === 'queued' || d.status === 'running'),
      ),
  })
  const saveStyle = useMutation({
    mutationFn: (themeId: ThemeId) =>
      api.setVisualStyle(scope, {
        theme_id: themeId,
        base_checkpoint: style.data?.base_checkpoint ?? null,
        seed_policy: style.data?.seed_policy,
        negative_guidance: style.data?.negative_guidance,
        style_lora_id: style.data?.style_lora_id ?? null,
      }),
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
    onSuccess: async () => {
      await qc.invalidateQueries({ queryKey: draftsKey })
      await invalidateProject()
    },
  })
  const discard = useMutation({
    mutationFn: (draftId: string) => api.discardVisualDraft(scope, draftId),
    onSuccess: () => void qc.invalidateQueries({ queryKey: draftsKey }),
  })
  const checkCanon = useMutation({
    mutationFn: (draftId: string) => api.checkVisualDraft(scope, draftId),
    onSuccess: (res, draftId) => {
      const findings = res.findings ?? []
      const notes = findings.map((f) => f.claim)
      setCheckResults((prev) => ({
        ...prev,
        [draftId]: { findings, notes: notes.length ? notes : ['Matches story facts.'] },
      }))
    },
  })
  const fixRegion = useMutation({
    mutationFn: (draftId: string) =>
      api.inpaintVisualDraft(scope, draftId, {
        region: firstFindingRegion(checkResults[draftId]?.findings),
        extra_prompt: extraPrompt.trim(),
      }),
    onSuccess: () => void qc.invalidateQueries({ queryKey: draftsKey }),
  })

  if (style.isPending || drafts.isPending) return <Loading>Loading pictures…</Loading>
  const items: VisualDraft[] = drafts.data?.items ?? []
  const actionBusy = keep.isPending || discard.isPending || checkCanon.isPending || fixRegion.isPending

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
        <label className="check small">
          <input
            type="checkbox"
            checked={includeSecrets}
            onChange={(event) => setIncludeSecrets(event.target.checked)}
          />
          <span>Include secret story facts in this picture</span>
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
      <ErrorNotice
        error={
          style.error ??
          drafts.error ??
          saveStyle.error ??
          preview.error ??
          generate.error ??
          keep.error ??
          discard.error ??
          checkCanon.error ??
          fixRegion.error
        }
        prefix="Picture action failed"
      />
      {preview.data && (
        <div className="notice plain small">
          <strong>Prompt:</strong> {preview.data.prompt}
          {preview.data.secrets_excluded > 0 && (
            <span className="muted"> · {plural(preview.data.secrets_excluded, 'secret fact')} kept out.</span>
          )}
          {preview.data.loras_used.length > 0 && (
            <span className="muted"> · {plural(preview.data.loras_used.length, 'LoRA')} selected.</span>
          )}
          {preview.data.composition_slots.length > 0 && (
            <div className="muted">
              Slots:{' '}
              {preview.data.composition_slots
                .map((s) => `${words(String(s.slot))} (${words(String(s.conditioning_mode))})`)
                .join(', ')}
            </div>
          )}
        </div>
      )}
      {items.length > 0 && (
        <ul className="rows" aria-label="Generated picture drafts">
          {items.map((draft) => (
            <li key={draft.id} className="row row-wrap">
              {(draft.status === 'ready' || draft.status === 'kept') && (
                <ScopedImage
                  cacheKey={`visual-draft:${scope.workspaceId ?? ''}:${scope.projectId}:${scope.branchId ?? ''}:${draft.id}:${draft.status}`}
                  load={() => api.visualDraftImageUrl(scope, draft.id)}
                  alt={`${draft.task} draft`}
                  style={{ maxWidth: '160px', borderRadius: '6px' }}
                />
              )}
              <span className="grow stack tight">
                <span>
                  <Badge>{DRAFT_STATUS_LABELS[draft.status] ?? words(draft.status)}</Badge>{' '}
                  <span className="small muted">
                    {THEME_LABELS[draft.theme_id] ?? words(draft.theme_id)} ·{' '}
                    {TASK_LABELS[draft.task] ?? words(draft.task)}
                  </span>
                </span>
                <span className="small">{draft.prompt_text}</span>
                {checkResults[draft.id]?.notes.map((line, i) => (
                  <span className="small muted" key={i}>
                    Check: {line}
                  </span>
                ))}
              </span>
              {canWrite && draft.status === 'ready' && (
                <div className="actions">
                  <Button size="sm" variant="primary" disabled={actionBusy} onClick={() => keep.mutate(draft.id)}>
                    Keep
                  </Button>
                  <Button size="sm" variant="ghost" disabled={actionBusy} onClick={() => checkCanon.mutate(draft.id)}>
                    Check against canon
                  </Button>
                  <Button size="sm" variant="ghost" disabled={actionBusy} onClick={() => fixRegion.mutate(draft.id)}>
                    Fix region
                  </Button>
                  <Button size="sm" variant="ghost" disabled={actionBusy} onClick={() => discard.mutate(draft.id)}>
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
      <Button size="sm" variant="ghost" aria-expanded={false} onClick={() => setOpen(true)}>
        Generate picture
      </Button>
    )
  }
  return (
    <section className="card stack tight" aria-label="Picture drafts">
      <div className="row spread row-center">
        <strong>Generate picture</strong>
        <Button size="sm" variant="ghost" aria-expanded={true} onClick={() => setOpen(false)}>
          Close
        </Button>
      </div>
      <VisualStudioPanel targetKind={targetKind} targetId={targetId} defaultTask={defaultTask} />
    </section>
  )
}

export function WorkspaceGpuCard({ workspaceId }: { workspaceId: string }) {
  const qc = useQueryClient()
  const [open, setOpen] = useState(false)
  const [draftBaseUrl, setDraftBaseUrl] = useState<string | null>(null)
  const [token, setToken] = useState('')
  const [draftEnabled, setDraftEnabled] = useState<boolean | null>(null)
  const [draftAllowCustom, setDraftAllowCustom] = useState<boolean | null>(null)
  const [saved, setSaved] = useState(false)
  const query = useQuery({
    queryKey: ['workspace-gpu', workspaceId],
    queryFn: () => api.getWorkspaceGpuEndpoint(workspaceId),
    enabled: open && Boolean(workspaceId),
  })
  const baseUrl = draftBaseUrl ?? query.data?.base_url ?? ''
  const enabled = draftEnabled ?? query.data?.enabled ?? false
  const allowCustom = draftAllowCustom ?? query.data?.allow_custom_workflows ?? false
  const save = useMutation({
    mutationFn: () =>
      api.putWorkspaceGpuEndpoint(workspaceId, {
        base_url: baseUrl.trim(),
        enabled,
        allow_custom_workflows: allowCustom,
        ...(token.trim() ? { bearer_token: token.trim() } : {}),
      }),
    onSuccess: async () => {
      setToken('')
      setDraftBaseUrl(null)
      setDraftEnabled(null)
      setDraftAllowCustom(null)
      setSaved(true)
      await qc.invalidateQueries({ queryKey: ['workspace-gpu', workspaceId] })
    },
  })

  if (!open) {
    return (
      <div>
        <Button size="sm" variant="ghost" aria-expanded={false} onClick={() => setOpen(true)}>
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
      <div className="row spread row-center">
        <h2>Picture server (GPU)</h2>
        <Button size="sm" variant="ghost" aria-expanded={true} onClick={() => setOpen(false)}>
          Close
        </Button>
      </div>
      {query.isPending && <Loading>Loading…</Loading>}
      <form className="stack tight" onSubmit={onSubmit}>
        <Field label="Server address">
          {(props) => (
            <input
              {...props}
              value={baseUrl}
              onChange={(e) => {
                setDraftBaseUrl(e.target.value)
                setSaved(false)
              }}
            />
          )}
        </Field>
        <Field label="Access token (optional)">
          {(props) => (
            <input
              {...props}
              type="password"
              value={token}
              onChange={(e) => {
                setToken(e.target.value)
                setSaved(false)
              }}
            />
          )}
        </Field>
        <label className="check small">
          <input
            type="checkbox"
            checked={enabled}
            onChange={(e) => {
              setDraftEnabled(e.target.checked)
              setSaved(false)
            }}
          />
          <span>Use this workspace server</span>
        </label>
        <label className="check small">
          <input
            type="checkbox"
            checked={allowCustom}
            onChange={(e) => {
              setDraftAllowCustom(e.target.checked)
              setSaved(false)
            }}
          />
          <span>Allow custom workflows on this server</span>
        </label>
        <ErrorNotice error={query.error} prefix="Could not load server settings" />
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
  const qc = useQueryClient()
  const [open, setOpen] = useState(false)
  const [draftBaseUrl, setDraftBaseUrl] = useState<string | null>(null)
  const [token, setToken] = useState('')
  const [draftDailyImages, setDraftDailyImages] = useState<number | null>(null)
  const [draftDailyLoras, setDraftDailyLoras] = useState<number | null>(null)
  const [draftEnabled, setDraftEnabled] = useState<boolean | null>(null)
  const [saved, setSaved] = useState(false)
  const query = useQuery({
    queryKey: ['site-gpu-setup'],
    queryFn: () => api.getSiteGpuSetup(),
    enabled: open,
  })
  const baseUrl = draftBaseUrl ?? query.data?.base_url ?? ''
  const enabled = draftEnabled ?? query.data?.enabled ?? false
  const dailyImages = draftDailyImages ?? query.data?.daily_image_quota ?? 50
  const dailyLoras = draftDailyLoras ?? query.data?.daily_lora_quota ?? 2
  const save = useMutation({
    mutationFn: () =>
      api.putSiteGpuSetup({
        base_url: baseUrl.trim(),
        enabled,
        daily_image_quota: dailyImages,
        daily_lora_quota: dailyLoras,
        ...(token.trim() ? { bearer_token: token.trim() } : {}),
      }),
    onSuccess: async () => {
      setToken('')
      setDraftBaseUrl(null)
      setDraftEnabled(null)
      setDraftDailyImages(null)
      setDraftDailyLoras(null)
      setSaved(true)
      await qc.invalidateQueries({ queryKey: ['site-gpu-setup'] })
    },
  })

  if (!open) {
    return (
      <div>
        <Button size="sm" variant="ghost" aria-expanded={false} onClick={() => setOpen(true)}>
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
        <Button size="sm" variant="ghost" aria-expanded={true} onClick={() => setOpen(false)}>
          Close
        </Button>
      </div>
      {query.isPending && <Loading>Loading…</Loading>}
      <form className="stack tight" onSubmit={onSubmit}>
        <Field label="Server address">
          {(props) => (
            <input
              {...props}
              value={baseUrl}
              onChange={(e) => {
                setDraftBaseUrl(e.target.value)
                setSaved(false)
              }}
            />
          )}
        </Field>
        <div className="grid-2">
          <Field label="Daily images per workspace">
            {(props) => (
              <input
                {...props}
                type="number"
                min={0}
                value={dailyImages}
                onChange={(e) => {
                  setDraftDailyImages(Number(e.target.value) || 0)
                  setSaved(false)
                }}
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
                onChange={(e) => {
                  setDraftDailyLoras(Number(e.target.value) || 0)
                  setSaved(false)
                }}
              />
            )}
          </Field>
        </div>
        <Field label="Access token (optional)">
          {(props) => (
            <input
              {...props}
              type="password"
              value={token}
              onChange={(e) => {
                setToken(e.target.value)
                setSaved(false)
              }}
            />
          )}
        </Field>
        <label className="check small">
          <input
            type="checkbox"
            checked={enabled}
            onChange={(e) => {
              setDraftEnabled(e.target.checked)
              setSaved(false)
            }}
          />
          <span>Enable shared picture server</span>
        </label>
        <ErrorNotice error={query.error} prefix="Could not load site server settings" />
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
