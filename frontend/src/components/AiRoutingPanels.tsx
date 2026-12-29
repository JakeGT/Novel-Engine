import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState, type FormEvent } from 'react'
import { api, isApiError, type AiProvider, type Scope } from '../api/client'
import type { components } from '../api/schema'
import { words } from '../lib/words'
import { Badge, Button, ConfirmDialog, ErrorNotice, Field } from './ui'

type Schemas = components['schemas']
type ModelRole = Schemas['ModelRole']
type ReasoningEffort = Schemas['ReasoningEffort']
type CustomEndpoint = Schemas['CustomEndpointModel']

const EFFORTS: { value: ReasoningEffort; label: string }[] = [
  { value: 'default', label: 'Model default' },
  { value: 'none', label: 'None (off)' },
  { value: 'low', label: 'Low' },
  { value: 'medium', label: 'Medium' },
  { value: 'high', label: 'High' },
]

/**
 * Shown on hosted sites only when the operator requires 18+/AUP confirmation before
 * assistant calls and media uploads (ADR-029). Hidden on local/self-hosted installs.
 */
export function HostedAupBanner({ workspaceId }: { workspaceId: string }) {
  const queryClient = useQueryClient()
  const status = useQuery({
    queryKey: ['ai-aup', workspaceId],
    queryFn: () => api.aupStatus(workspaceId),
    enabled: Boolean(workspaceId),
  })
  const accept = useMutation({
    mutationFn: () => api.acceptAup(workspaceId),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ['ai-aup', workspaceId] })
    },
  })

  if (status.isError && !(isApiError(status.error) && status.error.status === 404)) {
    return <ErrorNotice error={status.error} prefix="Could not check hosted policy status" />
  }
  if (!status.data || !status.data.required || status.data.accepted) return null

  return (
    <section className="card" aria-labelledby="aup-heading">
      <div className="card-head">
        <div>
          <h2 id="aup-heading">Hosted Acceptable Use Policy (18+)</h2>
          <p className="muted small">
            Version {status.data.version}. Reading, editing, exporting, and deleting your stories
            always work; confirm below to enable assistant generation and picture uploads.
          </p>
        </div>
        <Badge tone="warn">Action needed</Badge>
      </div>
      <p>{status.data.summary}</p>
      <ErrorNotice error={accept.error} prefix="Could not save confirmation" />
      <div className="actions">
        <Button
          variant="primary"
          disabled={accept.isPending}
          onClick={() => accept.mutate()}
        >
          {accept.isPending ? 'Saving…' : 'I am 18+ and agree'}
        </Button>
      </div>
    </section>
  )
}

/**
 * Collapsible custom OpenAI-compatible endpoints manager (ADR-029).
 * Supports third-party ZDR/open-weight gateways (Featherless, NanoGPT, Venice, etc.)
 * and self-hosted OpenAI-compatible servers.
 */
export function CustomEndpointsCard({
  workspaceId,
  hosted = false,
}: {
  workspaceId: string
  hosted?: boolean
}) {
  const queryClient = useQueryClient()
  const endpoints = useQuery({
    queryKey: ['ai-endpoints', workspaceId],
    queryFn: () => api.listCustomEndpoints(workspaceId),
    enabled: Boolean(workspaceId),
  })
  const [label, setLabel] = useState('')
  const [baseUrl, setBaseUrl] = useState('')
  const [apiKey, setApiKey] = useState('')
  const [structuredMode, setStructuredMode] = useState<'schema' | 'prompted'>('schema')
  const [supportsImages, setSupportsImages] = useState(false)
  const [supportsStreaming, setSupportsStreaming] = useState(true)
  const [labelError, setLabelError] = useState<string | null>(null)
  const [urlError, setUrlError] = useState<string | null>(null)
  const [removing, setRemoving] = useState<CustomEndpoint | null>(null)

  const invalidate = () =>
    Promise.all([
      queryClient.invalidateQueries({ queryKey: ['ai-endpoints', workspaceId] }),
      queryClient.invalidateQueries({ queryKey: ['ai-roles', workspaceId] }),
      queryClient.invalidateQueries({ queryKey: ['ai-project-roles', workspaceId] }),
      queryClient.invalidateQueries({ queryKey: ['ai-settings', workspaceId] }),
    ])

  const create = useMutation({
    mutationFn: () =>
      api.createCustomEndpoint(workspaceId, {
        label: label.trim(),
        base_url: baseUrl.trim(),
        structured_mode: structuredMode,
        supports_images: supportsImages,
        supports_streaming: supportsStreaming,
        api_key: apiKey.trim() || null,
      }),
    onSuccess: async () => {
      setLabel('')
      setBaseUrl('')
      setApiKey('')
      setLabelError(null)
      setUrlError(null)
      await invalidate()
    },
  })

  const remove = useMutation({
    mutationFn: (endpointId: string) => api.deleteCustomEndpoint(workspaceId, endpointId),
    onSuccess: async () => {
      setRemoving(null)
      await invalidate()
    },
  })

  const onSubmit = (event: FormEvent) => {
    event.preventDefault()
    const nextLabelError = !label.trim() ? 'Give this endpoint a short name.' : null
    const nextUrlError = !baseUrl.trim() ? 'Enter the OpenAI-compatible base URL.' : null
    setLabelError(nextLabelError)
    setUrlError(nextUrlError)
    if (nextLabelError || nextUrlError) return
    create.mutate()
  }

  const list = endpoints.data ?? []

  return (
    <details className="card more" open={list.length > 0 || undefined}>
      <summary>
        <strong>Custom OpenAI-compatible endpoints</strong>
        {list.length > 0 && (
          <span className="muted small"> · {list.length} configured</span>
        )}
      </summary>
      <div className="stack mt-md">
        {endpoints.isError && !(isApiError(endpoints.error) && endpoints.error.status === 404) && (
          <ErrorNotice error={endpoints.error} prefix="Could not load custom endpoints" />
        )}
        <p className="muted small">
          Connect any OpenAI-compatible API (such as Featherless, NanoGPT, LLM Gateway, or a
          self-hosted vLLM server).{' '}
          {hosted
            ? 'Hosted sites require public https:// endpoints.'
            : 'Local installs allow http:// and private network servers.'}{' '}
          API keys are stored encrypted and never shown again.
        </p>

        {list.length > 0 && (
          <ul className="stack list-reset">
            {list.map((ep) => (
              <li key={ep.id} className="row spread panel-inset">
                <div className="grow">
                  <strong>{ep.label}</strong>{' '}
                  <span className="muted small">{ep.base_url}</span>
                  <div className="muted small">
                    JSON: {ep.structured_mode}
                    {ep.supports_images ? ' · vision' : ''}
                    {!ep.supports_streaming ? ' · no streaming' : ''}
                    {ep.has_api_key ? ` · key ${ep.key_hint}` : ' · no key'}
                  </div>
                </div>
                <Button
                  size="sm"
                  variant="danger-quiet"
                  aria-label={`Remove custom endpoint ${ep.label}`}
                  onClick={() => {
                    remove.reset()
                    setRemoving(ep)
                  }}
                >
                  Remove
                </Button>
              </li>
            ))}
          </ul>
        )}

        <form className="stack" onSubmit={onSubmit} noValidate>
          <div className="grid-2">
            <Field label="Name" hint="e.g. Featherless ZDR or Local vLLM" error={labelError}>
              {(props) => (
                <input
                  {...props}
                  value={label}
                  onChange={(e) => {
                    setLabel(e.target.value)
                    if (labelError) setLabelError(null)
                  }}
                />
              )}
            </Field>
            <Field
              label="Base URL"
              hint="Include /v1 if the provider uses it."
              error={urlError}
            >
              {(props) => (
                <input
                  {...props}
                  placeholder="https://api.example.com/v1"
                  autoComplete="off"
                  spellCheck={false}
                  value={baseUrl}
                  onChange={(e) => {
                    setBaseUrl(e.target.value)
                    if (urlError) setUrlError(null)
                  }}
                />
              )}
            </Field>
          </div>
          <div className="grid-2">
            <Field label="API key (optional)" hint="Leave blank for keyless local servers.">
              {(props) => (
                <input
                  {...props}
                  type="password"
                  autoComplete="off"
                  value={apiKey}
                  onChange={(e) => setApiKey(e.target.value)}
                />
              )}
            </Field>
            <Field label="Structured output">
              {(props) => (
                <select
                  {...props}
                  value={structuredMode}
                  onChange={(e) =>
                    setStructuredMode(e.target.value === 'prompted' ? 'prompted' : 'schema')
                  }
                >
                  <option value="schema">JSON Schema (falls back to prompted)</option>
                  <option value="prompted">Prompted JSON only</option>
                </select>
              )}
            </Field>
          </div>
          <div className="actions">
            <label className="check small">
              <input
                type="checkbox"
                checked={supportsImages}
                onChange={(e) => setSupportsImages(e.target.checked)}
              />
              <span>Endpoint supports image inputs</span>
            </label>
            <label className="check small">
              <input
                type="checkbox"
                checked={supportsStreaming}
                onChange={(e) => setSupportsStreaming(e.target.checked)}
              />
              <span>Supports streaming</span>
            </label>
          </div>
          <ErrorNotice error={create.error} prefix="Could not save custom endpoint" />
          <div className="actions">
            <Button variant="primary" type="submit" disabled={create.isPending}>
              {create.isPending ? 'Saving…' : 'Add custom endpoint'}
            </Button>
          </div>
        </form>
      </div>

      {removing && (
        <ConfirmDialog
          title={`Remove ${removing.label}?`}
          confirmLabel="Remove endpoint"
          keepLabel="Keep endpoint"
          busy={remove.isPending}
          error={remove.error}
          onCancel={() => {
            remove.reset()
            setRemoving(null)
          }}
          onConfirm={() => remove.mutate(removing.id)}
        >
          <p>
            Any task role currently routed to <strong>{removing.label}</strong> will fall back to
            the default model, and its stored key will be deleted.
          </p>
        </ConfirmDialog>
      )}
    </details>
  )
}

interface ProviderOption {
  id: string
  label: string
}

function RoleRow({
  label,
  description,
  override,
  resolved,
  options,
  onSave,
  onClear,
  busy,
}: {
  label: string
  description: string
  override?: Schemas['RoleRouteOverrideModel']
  resolved?: Schemas['ResolvedRoleRouteModel']
  options: ProviderOption[]
  onSave: (body: Schemas['SetRoleRouteRequest']) => void
  onClear: () => void
  busy: boolean
}) {
  const [provider, setProvider] = useState(
    override?.provider ?? resolved?.provider ?? options[0]?.id ?? '',
  )
  const [model, setModel] = useState(override?.model ?? '')
  const [effort, setEffort] = useState<ReasoningEffort>(
    override?.reasoning_effort ?? 'default',
  )
  const [err, setErr] = useState<string | null>(null)

  const preferredProvider = override?.provider ?? resolved?.provider
  const selectedProvider =
    provider && options.some((opt) => opt.id === provider)
      ? provider
      : preferredProvider && options.some((opt) => opt.id === preferredProvider)
        ? preferredProvider
        : options[0]?.id ?? ''

  const handleSubmit = (event: FormEvent) => {
    event.preventDefault()
    if (!selectedProvider) return setErr('Pick a provider first.')
    if (!model.trim()) return setErr('Type a model name.')
    setErr(null)
    onSave({ provider: selectedProvider, model: model.trim(), reasoning_effort: effort })
  }

  const effectiveText =
    resolved?.model && resolved.provider_label
      ? `${resolved.model} via ${resolved.provider_label}${
          resolved.reasoning_effort !== 'default'
            ? ` · reasoning: ${resolved.reasoning_effort}`
            : ''
        }`
      : 'Inherits default'

  return (
    <form onSubmit={handleSubmit} className="stack panel-inset" noValidate>
      <div className="row spread row-baseline">
        <div>
          <strong>{label}</strong>{' '}
          <Badge tone={override ? 'accent' : 'neutral'}>
            {override ? `Override (${words(override.source).toLowerCase()})` : resolved?.source ? words(resolved.source) : 'Default'}
          </Badge>
          <p className="muted small mt-xs">{description}</p>
        </div>
        <span className="muted small">Active: {effectiveText}</span>
      </div>
      <div className="grid-2">
        <Field label="Provider">
          {(props) => (
            <select
              {...props}
              aria-label={`${label} provider`}
              value={selectedProvider}
              onChange={(e) => setProvider(e.target.value)}
            >
              {options.map((opt) => (
                <option key={opt.id} value={opt.id}>
                  {opt.label}
                </option>
              ))}
            </select>
          )}
        </Field>
        <Field label="Model" error={err}>
          {(props) => (
            <input
              {...props}
              aria-label={`${label} model`}
              placeholder={resolved?.model || 'e.g. deepseek/deepseek-v4.1-flash'}
              autoComplete="off"
              spellCheck={false}
              value={model}
              onChange={(e) => setModel(e.target.value)}
            />
          )}
        </Field>
      </div>
      <div className="row spread row-end">
        <Field label="Reasoning effort">
          {(props) => (
            <select
              {...props}
              aria-label={`${label} reasoning effort`}
              value={effort}
              onChange={(e) => setEffort(e.target.value as ReasoningEffort)}
            >
              {EFFORTS.map((item) => (
                <option key={item.value} value={item.value}>
                  {item.label}
                </option>
              ))}
            </select>
          )}
        </Field>
        <div className="actions">
          {override && (
            <Button size="sm" type="button" disabled={busy} onClick={onClear}>
              Use default
            </Button>
          )}
          <Button size="sm" variant="primary" type="submit" disabled={busy || options.length === 0}>
            Save {label.toLowerCase()}
          </Button>
        </div>
      </div>
    </form>
  )
}

/**
 * Collapsible "Models by task" card (ADR-029).
 * Works for either workspace defaults (pass `workspaceId`) or per-story overrides (pass `scope`).
 */
export function RoleRoutesCard({
  workspaceId,
  scope,
  providers,
  connectedProviderIds,
}: {
  workspaceId: string
  scope?: Scope
  providers: AiProvider[]
  connectedProviderIds: string[]
}) {
  const queryClient = useQueryClient()
  const isProject = Boolean(scope?.projectId)
  const queryKey = isProject
    ? ['ai-project-roles', workspaceId, scope?.projectId]
    : ['ai-roles', workspaceId]

  const routes = useQuery({
    queryKey,
    queryFn: () =>
      isProject && scope ? api.projectRoleRoutes(scope) : api.workspaceRoleRoutes(workspaceId),
    enabled: Boolean(workspaceId) && (!isProject || Boolean(scope?.projectId)),
  })
  const endpoints = useQuery({
    queryKey: ['ai-endpoints', workspaceId],
    queryFn: () => api.listCustomEndpoints(workspaceId),
    enabled: Boolean(workspaceId),
  })

  const refreshRoutes = () =>
    Promise.all([
      queryClient.invalidateQueries({ queryKey }),
      ...(!isProject
        ? [queryClient.invalidateQueries({ queryKey: ['ai-project-roles', workspaceId] })]
        : []),
    ])

  const save = useMutation({
    mutationFn: ({ role, body }: { role: ModelRole; body: Schemas['SetRoleRouteRequest'] }) =>
      isProject && scope
        ? api.setProjectRoleRoute(scope, role, body)
        : api.setWorkspaceRoleRoute(workspaceId, role, body),
    onSuccess: refreshRoutes,
  })

  const clear = useMutation({
    mutationFn: (role: ModelRole) =>
      isProject && scope
        ? api.clearProjectRoleRoute(scope, role)
        : api.clearWorkspaceRoleRoute(workspaceId, role),
    onSuccess: refreshRoutes,
  })

  const data = routes.data
  const optionMap = new Map<string, ProviderOption>()
  for (const id of connectedProviderIds) {
    optionMap.set(id, { id, label: providers.find((p) => p.id === id)?.label ?? id })
  }
  for (const ep of endpoints.data ?? []) {
    optionMap.set(ep.provider_id, { id: ep.provider_id, label: `${ep.label} (custom)` })
  }
  for (const item of data?.resolved ?? []) {
    if (item.provider && !optionMap.has(item.provider)) {
      optionMap.set(item.provider, {
        id: item.provider,
        label: item.provider_label || providers.find((p) => p.id === item.provider)?.label || item.provider,
      })
    }
  }
  for (const item of data?.overrides ?? []) {
    if (item.provider && !optionMap.has(item.provider)) {
      optionMap.set(item.provider, {
        id: item.provider,
        label: providers.find((p) => p.id === item.provider)?.label ?? item.provider,
      })
    }
  }
  if (!optionMap.has('my_computer')) {
    optionMap.set('my_computer', { id: 'my_computer', label: 'Your own computer (connector)' })
  }
  const options = [...optionMap.values()]

  const overrideCount = data?.overrides.length ?? 0

  return (
    <details className="card more" open={overrideCount > 0 || undefined}>
      <summary>
        <strong>{isProject ? 'Models for this story (overrides)' : 'Models by task'}</strong>
        <span className="muted small">
          {' '}
          ·{' '}
          {overrideCount > 0
            ? `${overrideCount} custom ${overrideCount === 1 ? 'route' : 'routes'}`
            : 'All tasks use the default model'}
        </span>
      </summary>
      <div className="stack mt-md">
        {routes.isError && !(isApiError(routes.error) && routes.error.status === 404) && (
          <ErrorNotice error={routes.error} prefix="Could not load task model routes" />
        )}
        {endpoints.isError && !(isApiError(endpoints.error) && endpoints.error.status === 404) && (
          <ErrorNotice error={endpoints.error} prefix="Could not load custom endpoints" />
        )}
        <p className="muted small">
          {isProject
            ? 'Override the workspace models for this story alone (for example, routing an adult or dark story to a separate endpoint).'
            : 'Optionally send prose drafting, tool-calling agents, continuity checks, extraction, and vision to different models and reasoning levels.'}
        </p>
        <ErrorNotice error={save.error ?? clear.error} prefix="Could not update role model" />
        {data && (
          <div className="stack">
            {data.roles.map((def) => {
              const override = data.overrides.find((item) => item.role === def.role)
              const resolved = data.resolved.find((item) => item.role === def.role)
              return (
                <RoleRow
                  key={`${def.role}:${override?.provider ?? ''}:${override?.model ?? ''}:${override?.reasoning_effort ?? ''}`}
                  label={def.label}
                  description={def.description}
                  override={override}
                  resolved={resolved}
                  options={options}
                  busy={save.isPending || clear.isPending}
                  onSave={(body) => {
                    clear.reset()
                    save.mutate({ role: def.role, body })
                  }}
                  onClear={() => {
                    save.reset()
                    clear.mutate(def.role)
                  }}
                />
              )
            })}
          </div>
        )}
      </div>
    </details>
  )
}
