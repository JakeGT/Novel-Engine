import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useRef, useState } from 'react'
import { api } from '../api/client'
import type { components } from '../api/schema'
import { pollWhile } from '../lib/polling'
import { newRequestKey } from '../lib/studio'
import { plural, words } from '../lib/words'
import { scopedKey, useProject } from '../project'
import { ScopedImage } from './ScopedImage'
import { Badge, Button, ErrorNotice, Field, Loading } from './ui'

type LoraScopeKind = components['schemas']['LoraScopeKind']
type LoraDataset = components['schemas']['LoraDatasetModel']
type LoraAdapter = components['schemas']['LoraAdapterModel']

const SCOPE_OPTIONS: { value: LoraScopeKind; label: string }[] = [
  { value: 'character', label: 'Character' },
  { value: 'location', label: 'Location' },
  { value: 'item', label: 'Item / prop' },
  { value: 'style', label: 'Style' },
]

const SCOPE_LABELS: Record<string, string> = {
  character: 'Character',
  location: 'Location',
  item: 'Item / prop',
  style: 'Style',
}

const ADAPTER_STATUS_LABELS: Record<string, string> = {
  training: 'Training',
  awaiting_review: 'Awaiting review',
  active: 'Active',
  retired: 'Retired',
  failed: 'Failed',
}

const THEME_LABELS: Record<string, string> = {
  'anime-manga': 'Anime / Manga',
  'western-animation': 'Western Animation',
  realism: 'Realism',
  painterly: 'Painterly',
}

function parseOptionalInt(raw: string): { value: number | null; valid: boolean } {
  const trimmed = raw.trim()
  if (!trimmed) return { value: null, valid: true }
  const parsed = Number(trimmed)
  if (!Number.isInteger(parsed)) return { value: null, valid: false }
  return { value: parsed, valid: true }
}

export function LoraPanel({ entityId, subjectName }: { entityId?: string; subjectName?: string }) {
  const { scope, canWrite } = useProject()
  const qc = useQueryClient()
  const [name, setName] = useState(subjectName ?? '')
  const [scopeKind, setScopeKind] = useState<LoraScopeKind>('character')
  const [assetId, setAssetId] = useState('')
  const [versionId, setVersionId] = useState('')
  const [steps, setSteps] = useState('800')
  const [appliesFrom, setAppliesFrom] = useState('')
  const [appliesUntil, setAppliesUntil] = useState('')
  const [windowError, setWindowError] = useState<string | null>(null)
  const [bootstrapNotice, setBootstrapNotice] = useState<string | null>(null)
  const trainKeys = useRef<Record<string, string>>({})

  const dsKey = scopedKey(scope, 'lora-datasets')
  const lorasKey = scopedKey(scope, 'loras', entityId ?? 'all')

  const datasets = useQuery({ queryKey: dsKey, queryFn: () => api.listLoraDatasets(scope) })
  const adapters = useQuery({
    queryKey: lorasKey,
    queryFn: () => api.listLoras(scope, entityId),
    refetchInterval: (query) =>
      pollWhile(query, 3000, (data) => (data?.items ?? []).some((item) => item.status === 'training')),
  })

  const refresh = () => {
    void qc.invalidateQueries({ queryKey: dsKey })
    void qc.invalidateQueries({ queryKey: lorasKey })
  }

  const bootstrap = useMutation({
    mutationFn: () => api.bootstrapLora(scope, { entity_id: entityId ?? '', count: 2 }),
    onSuccess: () => {
      setBootstrapNotice('Turnaround drafts have been queued under Picture drafts.')
      void qc.invalidateQueries({ queryKey: scopedKey(scope, 'visual-drafts') })
    },
  })
  const createDs = useMutation({
    mutationFn: () =>
      api.createLoraDataset(scope, {
        entity_id: entityId ?? null,
        scope_kind: scopeKind,
        name: name.trim() || subjectName || 'Subject',
        items: assetId.trim()
          ? [{ asset_id: assetId.trim(), version_id: versionId.trim() || 'v1', caption: '' }]
          : [],
      }),
    onSuccess: () => {
      setAssetId('')
      setVersionId('')
      refresh()
    },
  })
  const captionDs = useMutation({
    mutationFn: (ds: LoraDataset) =>
      api.captionLoraDataset(scope, ds.id, { subject_name: subjectName || name.trim() || ds.trigger_word }),
    onSuccess: refresh,
  })
  const lockDs = useMutation({
    mutationFn: (datasetId: string) => api.lockLoraDataset(scope, datasetId),
    onSuccess: refresh,
  })
  const train = useMutation({
    mutationFn: (ds: LoraDataset) => {
      const key = (trainKeys.current[ds.id] ??= newRequestKey())
      return api.trainLora(scope, {
        dataset_id: ds.id,
        name: name.trim() || `${ds.trigger_word} model`,
        steps: Math.max(10, Number(steps) || 800),
        idempotency_key: key,
      })
    },
    onSuccess: (_, ds) => {
      delete trainKeys.current[ds.id]
      refresh()
    },
  })
  const activate = useMutation({
    mutationFn: ({
      adapterId,
      from,
      until,
    }: {
      adapterId: string
      from: number | null
      until: number | null
    }) =>
      api.activateLora(scope, adapterId, {
        applies_from: from,
        applies_until: until,
      }),
    onSuccess: refresh,
  })
  const retire = useMutation({
    mutationFn: (adapterId: string) => api.retireLora(scope, adapterId),
    onSuccess: refresh,
  })

  const onActivate = (adapterId: string) => {
    const parsedFrom = parseOptionalInt(appliesFrom)
    const parsedUntil = parseOptionalInt(appliesUntil)
    if (!parsedFrom.valid || !parsedUntil.valid) {
      setWindowError('Story-time bounds must be whole numbers.')
      return
    }
    if (
      parsedFrom.value !== null &&
      parsedUntil.value !== null &&
      parsedFrom.value > parsedUntil.value
    ) {
      setWindowError('Active-from story time cannot be after active-until story time.')
      return
    }
    setWindowError(null)
    activate.mutate({ adapterId, from: parsedFrom.value, until: parsedUntil.value })
  }

  if (datasets.isPending || adapters.isPending) return <Loading>Loading LoRA models…</Loading>

  const dsItems: LoraDataset[] = (datasets.data?.items ?? []).filter(
    (d) => !entityId || d.entity_id === entityId,
  )
  const adItems: LoraAdapter[] = adapters.data?.items ?? []

  return (
    <div className="stack tight">
      {canWrite && (
        <div className="stack tight">
          <div className="grid-2">
            <Field label="Model name">
              {(props) => (
                <input
                  {...props}
                  value={name}
                  placeholder={subjectName ?? 'Aria (Act II)'}
                  onChange={(e) => setName(e.target.value)}
                />
              )}
            </Field>
            <Field label="Scope">
              {(props) => (
                <select
                  {...props}
                  value={scopeKind}
                  onChange={(e) => setScopeKind(e.target.value as LoraScopeKind)}
                >
                  {SCOPE_OPTIONS.map((opt) => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </select>
              )}
            </Field>
          </div>
          <div className="grid-2">
            <Field label="Reference asset ID (optional)">
              {(props) => (
                <input
                  {...props}
                  value={assetId}
                  placeholder="ast_..."
                  onChange={(e) => setAssetId(e.target.value)}
                />
              )}
            </Field>
            <Field label="Version ID (optional)">
              {(props) => (
                <input
                  {...props}
                  value={versionId}
                  placeholder="ver_..."
                  onChange={(e) => setVersionId(e.target.value)}
                />
              )}
            </Field>
          </div>
          <div className="actions">
            {entityId && (
              <Button size="sm" variant="ghost" onClick={() => bootstrap.mutate()} disabled={bootstrap.isPending}>
                Bootstrap turnaround
              </Button>
            )}
            <Button
              size="sm"
              variant="primary"
              onClick={() => createDs.mutate()}
              disabled={createDs.isPending || !(name.trim() || subjectName)}
            >
              New dataset
            </Button>
          </div>
        </div>
      )}

      {bootstrapNotice && (
        <p className="notice ok small" role="status">
          {bootstrapNotice}
        </p>
      )}
      {windowError && (
        <p className="notice danger small" role="alert">
          {windowError}
        </p>
      )}
      <ErrorNotice
        error={
          datasets.error ??
          adapters.error ??
          bootstrap.error ??
          createDs.error ??
          captionDs.error ??
          lockDs.error ??
          train.error ??
          activate.error ??
          retire.error
        }
        prefix="LoRA action failed"
      />

      {dsItems.length > 0 && (
        <div className="stack tight">
          <strong className="small">Datasets (Gate 1)</strong>
          <div className="grid-2">
            <Field label="Training steps">
              {(props) => (
                <input {...props} value={steps} onChange={(e) => setSteps(e.target.value)} />
              )}
            </Field>
          </div>
          <ul className="rows" aria-label="LoRA datasets">
            {dsItems.map((ds) => (
              <li key={ds.id} className="row row-wrap">
                <span className="grow stack tight">
                  <span>
                    <Badge tone={ds.locked_at ? 'ok' : undefined}>
                      {ds.locked_at ? 'Locked' : 'Draft'}
                    </Badge>{' '}
                    <strong>{ds.trigger_word}</strong>{' '}
                    <span className="small muted">
                      {SCOPE_LABELS[ds.scope_kind] ?? words(ds.scope_kind)} · {plural(ds.items.length, 'frame')}
                    </span>
                  </span>
                </span>
                {canWrite && !ds.locked_at && (
                  <div className="actions">
                    <Button
                      size="sm"
                      variant="ghost"
                      disabled={captionDs.isPending || lockDs.isPending}
                      onClick={() => captionDs.mutate(ds)}
                    >
                      Draft captions
                    </Button>
                    <Button
                      size="sm"
                      variant="primary"
                      disabled={lockDs.isPending || captionDs.isPending}
                      onClick={() => lockDs.mutate(ds.id)}
                    >
                      Lock dataset
                    </Button>
                  </div>
                )}
                {canWrite && ds.locked_at && (
                  <Button
                    size="sm"
                    variant="primary"
                    disabled={train.isPending}
                    onClick={() => train.mutate(ds)}
                  >
                    Train LoRA
                  </Button>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}

      {adItems.length > 0 && (
        <div className="stack tight">
          <strong className="small">Models (Gate 2)</strong>
          {canWrite && (
            <div className="grid-2">
              <Field label="Active from story time (optional)">
                {(props) => (
                  <input
                    {...props}
                    value={appliesFrom}
                    placeholder="e.g. 10"
                    onChange={(e) => {
                      setAppliesFrom(e.target.value)
                      setWindowError(null)
                    }}
                  />
                )}
              </Field>
              <Field label="Active until story time (optional)">
                {(props) => (
                  <input
                    {...props}
                    value={appliesUntil}
                    placeholder="open-ended"
                    onChange={(e) => {
                      setAppliesUntil(e.target.value)
                      setWindowError(null)
                    }}
                  />
                )}
              </Field>
            </div>
          )}
          <ul className="rows" aria-label="LoRA models">
            {adItems.map((ad) => (
              <li key={ad.id} className="row row-wrap">
                <span className="grow stack tight">
                  <span>
                    <Badge tone={ad.status === 'active' ? 'ok' : undefined}>
                      {ADAPTER_STATUS_LABELS[ad.status] ?? words(ad.status)}
                    </Badge>{' '}
                    <strong>{ad.name}</strong>{' '}
                    <span className="small muted">
                      {ad.trigger_word} · {THEME_LABELS[ad.theme_id] ?? words(ad.theme_id)}
                      {ad.applies_from != null ? ` · from ${ad.applies_from}` : ''}
                      {ad.applies_until != null ? ` to ${ad.applies_until}` : ''}
                    </span>
                  </span>
                </span>
                {ad.has_validation_grid && (
                  <ScopedImage
                    cacheKey={`lora-grid:${scope.workspaceId ?? ''}:${scope.projectId}:${scope.branchId ?? ''}:${ad.id}`}
                    load={() => api.loraValidationGridUrl(scope, ad.id)}
                    alt={`${ad.name} validation grid`}
                    style={{ maxWidth: '160px', borderRadius: '6px' }}
                  />
                )}
                {canWrite && ad.status === 'awaiting_review' && (
                  <Button
                    size="sm"
                    variant="primary"
                    disabled={activate.isPending}
                    onClick={() => onActivate(ad.id)}
                  >
                    Activate
                  </Button>
                )}
                {canWrite && ad.status === 'active' && (
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={retire.isPending}
                    onClick={() => retire.mutate(ad.id)}
                  >
                    Retire
                  </Button>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  )
}

export function LoraDrawer({ entityId, subjectName }: { entityId?: string; subjectName?: string }) {
  const [open, setOpen] = useState(false)
  if (!open) {
    return (
      <Button size="sm" variant="ghost" onClick={() => setOpen(true)}>
        Train LoRA
      </Button>
    )
  }
  return (
    <section className="card stack tight" aria-label="LoRA training">
      <div className="actions" style={{ justifyContent: 'space-between' }}>
        <strong>LoRA training</strong>
        <Button size="sm" variant="ghost" onClick={() => setOpen(false)}>
          Close
        </Button>
      </div>
      <LoraPanel entityId={entityId} subjectName={subjectName} />
    </section>
  )
}
