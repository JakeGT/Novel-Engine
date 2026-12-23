import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api/client'
import type { components } from '../api/schema'
import { Badge, Button, EmptyState, ErrorNotice, Field, Loading } from '../components/ui'
import { scopedKey, useProject } from '../project'

type Schemas = components['schemas']
type WorldDossier = Schemas['WorldDossierModel']
type WorldDossierContent = Schemas['WorldDossierContent']
type ParallelismMode = Schemas['ParallelismMode']
type ResearchEffort = Schemas['ResearchEffort']

const PARALLELISM_OPTIONS: { value: ParallelismMode; label: string; help: string }[] = [
  {
    value: 'real_world',
    label: 'Real-world grounded',
    help: 'Keeps real place names, streets, and dates intact for contemporary or historical fiction.',
  },
  {
    value: 'fictional_parallel',
    label: 'Fictional parallel',
    help: 'Preserves real layout, districts, and travel times under fictional names while hiding real names from scene drafting.',
  },
  {
    value: 'loose_inspiration',
    label: 'Loose inspiration',
    help: 'Borrows distinctive civic structure, architecture, and local atmosphere without strict 1:1 geography.',
  },
]

const EFFORT_OPTIONS: { value: ResearchEffort; label: string; help: string }[] = [
  {
    value: 'quick',
    label: 'Quick',
    help: 'Open geographic and encyclopedic data only. Works with no search key.',
  },
  {
    value: 'standard',
    label: 'Standard',
    help: 'Adds web search across heritage archives, local news, and public forums.',
  },
  {
    value: 'deep',
    label: 'Deep',
    help: 'Multi-hop neighborhood research plus public-forum local lore and atmosphere.',
  },
]

const TIER_META: Record<string, { label: string; tone: 'ok' | 'neutral' | 'warn' }> = {
  gazetteer: { label: 'Gazetteer', tone: 'ok' },
  historical: { label: 'Historical', tone: 'neutral' },
  local_lore: { label: 'Local lore', tone: 'warn' },
}

const STATUS_TONE: Record<string, 'neutral' | 'warn' | 'ok' | 'danger'> = {
  queued: 'warn',
  running: 'warn',
  draft: 'ok',
  seeded: 'ok',
  cancelled: 'neutral',
  failed: 'danger',
}

/**
 * Guided Real-World Research & Parallel Worldbuilding workspace (ADR-032, WLD-001).
 */
export function WorldResearchPage() {
  const { scope, canWrite } = useProject()
  const client = useQueryClient()
  const base = `/projects/${scope.projectId}`

  const [anchorQuery, setAnchorQuery] = useState('')
  const [eraGenreBrief, setEraGenreBrief] = useState('')
  const [parallelism, setParallelism] = useState<ParallelismMode>('fictional_parallel')
  const [effort, setEffort] = useState<ResearchEffort>('quick')
  const [travelMode, setTravelMode] = useState('walking')
  const [drillDownEntityId, setDrillDownEntityId] = useState('')
  const [drillFocus, setDrillFocus] = useState('')
  const [showExcerptDrawer, setShowExcerptDrawer] = useState(false)
  const [excerptTitle, setExcerptTitle] = useState('')
  const [excerptSource, setExcerptSource] = useState('pasted local notes')
  const [excerptBody, setExcerptBody] = useState('')
  const [stagedExcerpts, setStagedExcerpts] = useState<
    { title: string; source_label: string; content: string }[]
  >([])
  const [selectedDossierId, setSelectedDossierId] = useState<string | null>(null)
  const [selectedMapKey, setSelectedMapKey] = useState<string | null>(null)
  const [draftEdits, setDraftEdits] = useState<{
    dossierId: string
    content: WorldDossierContent
  } | null>(null)
  const [tierFilter, setTierFilter] = useState<'all' | 'gazetteer' | 'historical' | 'local_lore'>('all')
  const [seedBanner, setSeedBanner] = useState<Schemas['SeedReviewResponse'] | null>(null)
  const [visualBanner, setVisualBanner] = useState<Schemas['SeedVisualsResponse'] | null>(null)

  const enabledQuery = useQuery({
    queryKey: scopedKey(scope, 'research-enabled'),
    queryFn: () => api.getProjectResearchEnabled(scope),
  })

  const dossiersQuery = useQuery({
    queryKey: scopedKey(scope, 'world-dossiers'),
    queryFn: () => api.listWorldDossiers(scope),
    refetchInterval: (query) => {
      const active = (query.state.data?.items ?? []).some(
        (d) => d.status === 'queued' || d.status === 'running',
      )
      return active ? 3_000 : false
    },
  })

  const parallelMapQuery = useQuery({
    queryKey: scopedKey(scope, 'world-parallel-map'),
    queryFn: () => api.listParallelMap(scope),
  })

  const toggleEnabled = useMutation({
    mutationFn: (enabled: boolean) => api.setProjectResearchEnabled(scope, enabled),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: scopedKey(scope, 'research-enabled') })
    },
  })

  const estimateMut = useMutation({
    mutationFn: () =>
      api.estimateWorldResearch(scope, {
        anchor_query: drillDownEntityId ? drillFocus : anchorQuery,
        parallelism_mode: parallelism,
        effort,
        drill_down_entity_id: drillDownEntityId || null,
        focus: drillFocus,
        manual_excerpts: stagedExcerpts,
      }),
  })

  const startMut = useMutation({
    mutationFn: () =>
      api.startWorldDossier(scope, {
        anchor_query: drillDownEntityId ? drillFocus : anchorQuery,
        era_genre_brief: eraGenreBrief,
        parallelism_mode: parallelism,
        effort,
        travel_mode: travelMode,
        drill_down_entity_id: drillDownEntityId || null,
        focus: drillFocus,
        manual_excerpts: stagedExcerpts,
        confirmed_tokens: estimateMut.data?.total_tokens ?? 20_000,
      }),
    onSuccess: (res) => {
      setSelectedDossierId(res.dossier.id)
      setDraftEdits(null)
      setStagedExcerpts([])
      void client.invalidateQueries({ queryKey: scopedKey(scope, 'world-dossiers') })
    },
  })

  const saveEditsMut = useMutation({
    mutationFn: (input: { dossierId: string; content: WorldDossierContent }) =>
      api.updateWorldDossier(scope, input.dossierId, { content: input.content }),
    onSuccess: () => {
      setDraftEdits(null)
      void client.invalidateQueries({ queryKey: scopedKey(scope, 'world-dossiers') })
    },
  })

  const seedReviewMut = useMutation({
    mutationFn: (dossierId: string) =>
      api.seedWorldDossierToReview(scope, dossierId, {
        include_events: true,
        include_distances: true,
      }),
    onSuccess: (res) => {
      setSeedBanner(res)
      void client.invalidateQueries({ queryKey: scopedKey(scope, 'world-dossiers') })
      void client.invalidateQueries({ queryKey: scopedKey(scope, 'world-parallel-map') })
      void client.invalidateQueries({ queryKey: scopedKey(scope, 'mutations', 'open') })
    },
  })

  const seedVisualsMut = useMutation({
    mutationFn: (dossierId: string) => api.seedWorldDossierVisuals(scope, dossierId, {}),
    onSuccess: (res) => {
      setVisualBanner(res)
    },
  })

  const dossiers = dossiersQuery.data?.items ?? []
  const parallelMappings = parallelMapQuery.data?.items ?? []
  const activeDossier: WorldDossier | null =
    dossiers.find((d) => d.id === selectedDossierId) ?? dossiers[0] ?? null
  const activeContent: WorldDossierContent | null =
    activeDossier == null
      ? null
      : draftEdits?.dossierId === activeDossier.id
        ? draftEdits.content
        : activeDossier.content

  const places = activeContent?.places ?? []
  const factions = activeContent?.factions ?? []
  const events = activeContent?.events ?? []
  const distances = activeContent?.distances ?? []
  const cultureNotes = activeContent?.culture_notes ?? []
  const citations = activeContent?.citations ?? []
  const manualExcerpts = activeContent?.manual_excerpts ?? []
  const notices = activeContent?.notices ?? []

  const filteredPlaces =
    tierFilter === 'all' ? places : places.filter((p) => p.reliability_tier === tierFilter)
  const mappedPlaces = places.filter((p) => p.norm_x != null && p.norm_y != null)
  const placeByKey = new Map(places.map((p) => [p.key, p]))
  const inspectedPlace =
    mappedPlaces.find((p) => p.key === selectedMapKey) ?? mappedPlaces[0] ?? null

  const updateDraftContent = (updater: (prev: WorldDossierContent) => WorldDossierContent) => {
    if (!activeDossier || !activeContent) return
    setDraftEdits({ dossierId: activeDossier.id, content: updater(activeContent) })
  }

  const addStagedExcerpt = () => {
    if (!excerptTitle.trim() || !excerptBody.trim()) return
    setStagedExcerpts((prev) => [
      ...prev,
      {
        title: excerptTitle.trim(),
        source_label: excerptSource.trim() || 'author notes',
        content: excerptBody.trim(),
      },
    ])
    setExcerptTitle('')
    setExcerptBody('')
  }

  const researchEnabled = enabledQuery.data?.enabled ?? false
  const canStart = canWrite && researchEnabled && (Boolean(anchorQuery.trim()) || Boolean(drillDownEntityId))

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1>World research</h1>
          <p className="muted">
            Ground your setting in a real place, adapt geography and travel times for a fictional
            parallel, or gather local texture before sending a reviewed batch to your story bible.
          </p>
        </div>
        {canWrite && (
          <div className="row" style={{ gap: '0.5rem', alignItems: 'center' }}>
            <Badge tone={researchEnabled ? 'ok' : 'warn'}>
              {researchEnabled ? 'Web research on' : 'Web research off'}
            </Badge>
            <Button
              size="sm"
              variant={researchEnabled ? 'ghost' : 'primary'}
              disabled={toggleEnabled.isPending}
              onClick={() => toggleEnabled.mutate(!researchEnabled)}
            >
              {researchEnabled ? 'Turn off' : 'Turn on for this story'}
            </Button>
          </div>
        )}
      </div>

      {!researchEnabled && (
        <div className="panel" style={{ marginBottom: '1rem' }}>
          <p className="muted" style={{ margin: 0 }}>
            Web research is opt-in per story. Turn it on above to look up open geographic and
            encyclopedic data (works even with no search key on Quick effort).
          </p>
        </div>
      )}

      <ErrorNotice error={toggleEnabled.error ?? estimateMut.error ?? startMut.error ?? saveEditsMut.error ?? seedReviewMut.error ?? seedVisualsMut.error} />

      <section className="panel" aria-label="Start world research">
        <h2 style={{ marginTop: 0 }}>Guided world builder</h2>
        <div className="grid-2" style={{ gap: '1rem' }}>
          <Field
            label="Real-world anchor place"
            hint="City, town, coast, or region — for example Exeter, Devon or Bristol, UK."
          >
            {(props) => (
              <input
                {...props}
                type="text"
                placeholder="e.g. Exeter, Devon"
                value={anchorQuery}
                disabled={Boolean(drillDownEntityId)}
                onChange={(e) => setAnchorQuery(e.target.value)}
              />
            )}
          </Field>
          <Field
            label="Era, genre, or focus brief"
            hint="Guides how districts, institutions, and atmosphere are adapted."
          >
            {(props) => (
              <input
                {...props}
                type="text"
                placeholder="e.g. 1840s gaslamp harbour mystery"
                value={eraGenreBrief}
                onChange={(e) => setEraGenreBrief(e.target.value)}
              />
            )}
          </Field>
        </div>

        {parallelMappings.length > 0 && (
          <div className="grid-2" style={{ gap: '1rem', marginTop: '0.75rem' }}>
            <Field
              label="Or drill down on a mapped place"
              hint="Translates your fictional place back to its real counterpart without sending story secrets."
            >
              {(props) => (
                <select
                  {...props}
                  value={drillDownEntityId}
                  onChange={(e) => setDrillDownEntityId(e.target.value)}
                >
                  <option value="">Start a fresh anchor search</option>
                  {parallelMappings.map((m) => (
                    <option key={m.id} value={m.canon_entity_id}>
                      {m.fictional_name} (from {m.real_world_name})
                    </option>
                  ))}
                </select>
              )}
            </Field>
            {drillDownEntityId && (
              <Field label="Drill-down focus">
                {(props) => (
                  <input
                    {...props}
                    type="text"
                    placeholder="e.g. 1840s docks and warehouses"
                    value={drillFocus}
                    onChange={(e) => setDrillFocus(e.target.value)}
                  />
                )}
              </Field>
            )}
          </div>
        )}

        <div style={{ marginTop: '1rem' }}>
          <span className="field-label">Parallelism dial</span>
          <div className="row" role="group" aria-label="Parallelism mode" style={{ gap: '0.5rem', flexWrap: 'wrap', marginTop: '0.35rem' }}>
            {PARALLELISM_OPTIONS.map((opt) => (
              <Button
                key={opt.value}
                size="sm"
                variant={parallelism === opt.value ? 'primary' : 'default'}
                onClick={() => setParallelism(opt.value)}
              >
                {opt.label}
              </Button>
            ))}
          </div>
          <p className="muted" style={{ marginTop: '0.35rem', fontSize: '0.9rem' }}>
            {PARALLELISM_OPTIONS.find((o) => o.value === parallelism)?.help}
          </p>
        </div>

        <div className="grid-2" style={{ gap: '1rem', marginTop: '0.75rem' }}>
          <div>
            <span className="field-label">Research effort</span>
            <div className="row" role="group" aria-label="Research effort" style={{ gap: '0.5rem', marginTop: '0.35rem' }}>
              {EFFORT_OPTIONS.map((opt) => (
                <Button
                  key={opt.value}
                  size="sm"
                  variant={effort === opt.value ? 'primary' : 'default'}
                  onClick={() => setEffort(opt.value)}
                >
                  {opt.label}
                </Button>
              ))}
            </div>
            <p className="muted" style={{ marginTop: '0.35rem', fontSize: '0.9rem' }}>
              {EFFORT_OPTIONS.find((o) => o.value === effort)?.help}
            </p>
          </div>
          <Field label="Default travel pace">
            {(props) => (
              <select
                {...props}
                value={travelMode}
                onChange={(e) => setTravelMode(e.target.value)}
              >
                <option value="walking">On foot (walking)</option>
                <option value="coach">Horse / carriage (coach)</option>
                <option value="rail">Steam / rail</option>
                <option value="car">Motor car</option>
              </select>
            )}
          </Field>
        </div>

        <div style={{ marginTop: '0.75rem' }}>
          <Button
            size="sm"
            variant="ghost"
            onClick={() => setShowExcerptDrawer((v) => !v)}
          >
            {showExcerptDrawer ? 'Hide pasted notes' : `Attach pasted local notes (${stagedExcerpts.length})`}
          </Button>
          {showExcerptDrawer && (
            <div className="panel" style={{ marginTop: '0.5rem' }}>
              <p className="muted" style={{ marginTop: 0 }}>
                Paste excerpts from private local history groups, interviews, or field notes. They
                are tagged as Local lore and never scraped from login-walled sites.
              </p>
              <div className="grid-2" style={{ gap: '0.75rem' }}>
                <Field label="Excerpt title">
                  {(props) => (
                    <input
                      {...props}
                      type="text"
                      placeholder="e.g. Local heritage group note"
                      value={excerptTitle}
                      onChange={(e) => setExcerptTitle(e.target.value)}
                    />
                  )}
                </Field>
                <Field label="Source label">
                  {(props) => (
                    <input
                      {...props}
                      type="text"
                      value={excerptSource}
                      onChange={(e) => setExcerptSource(e.target.value)}
                    />
                  )}
                </Field>
              </div>
              <Field label="Pasted text">
                {(props) => (
                  <textarea
                    {...props}
                    rows={3}
                    placeholder="Paste street slang, local rivalries, or sensory details..."
                    value={excerptBody}
                    onChange={(e) => setExcerptBody(e.target.value)}
                  />
                )}
              </Field>
              <Button size="sm" onClick={addStagedExcerpt} disabled={!excerptTitle.trim() || !excerptBody.trim()}>
                Add excerpt
              </Button>
              {stagedExcerpts.length > 0 && (
                <ul style={{ marginTop: '0.5rem' }}>
                  {stagedExcerpts.map((ex, idx) => (
                    <li key={`${ex.title}-${idx}`}>
                      <strong>{ex.title}</strong> ({ex.source_label})
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}
        </div>

        {estimateMut.data && (
          <div className="panel" style={{ marginTop: '0.75rem' }}>
            <strong>Estimated run:</strong> {estimateMut.data.open_data_calls} open-data lookups,{' '}
            {estimateMut.data.web_search_queries} web queries, ~{estimateMut.data.total_tokens.toLocaleString()} tokens.
            {(estimateMut.data.notices ?? []).map((n, i) => (
              <p key={i} className="muted" style={{ margin: '0.25rem 0 0' }}>
                {n}
              </p>
            ))}
          </div>
        )}

        <div className="row" style={{ gap: '0.5rem', marginTop: '1rem' }}>
          <Button
            disabled={estimateMut.isPending || (!anchorQuery.trim() && !drillDownEntityId)}
            onClick={() => estimateMut.mutate()}
          >
            Estimate cost
          </Button>
          <Button
            variant="primary"
            disabled={!canStart || startMut.isPending}
            onClick={() => startMut.mutate()}
          >
            {startMut.isPending ? 'Starting…' : 'Start research'}
          </Button>
        </div>
      </section>

      {seedBanner && (
        <div className="panel" style={{ marginTop: '1rem' }}>
          <strong>Sent to your review queue:</strong> {seedBanner.operations_count} proposed changes,{' '}
          {seedBanner.notes_saved} cited notes saved, and {seedBanner.mappings_saved} parallel links recorded.{' '}
          <Link to={`${base}/review/${seedBanner.proposal_id}`}>Open in Review</Link>
        </div>
      )}

      {visualBanner && (
        <div className="panel" style={{ marginTop: '1rem' }}>
          <strong>Visual cues applied</strong> ({visualBanner.theme_id}).
          {visualBanner.negative_guidance && (
            <p className="muted" style={{ margin: '0.25rem 0' }}>
              Avoid cues: {visualBanner.negative_guidance}
            </p>
          )}
          {(visualBanner.prompt_seeds ?? []).length > 0 && (
            <ul style={{ margin: '0.25rem 0 0' }}>
              {(visualBanner.prompt_seeds ?? []).map((seed, i) => (
                <li key={i}>{seed}</li>
              ))}
            </ul>
          )}
        </div>
      )}

      <section style={{ marginTop: '1.5rem' }} aria-label="Saved world dossiers">
        <h2>World dossiers</h2>
        {dossiersQuery.isLoading ? (
          <Loading>Loading world dossiers…</Loading>
        ) : dossiers.length === 0 ? (
          <EmptyState
            title="No world dossiers yet"
            body="Search a real city or region above to gather districts, travel times, history, and atmosphere."
          />
        ) : (
          <>
            <div className="row" role="group" aria-label="Choose a dossier" style={{ gap: '0.5rem', flexWrap: 'wrap', marginBottom: '1rem' }}>
              {dossiers.map((d) => (
                <Button
                  key={d.id}
                  size="sm"
                  variant={activeDossier?.id === d.id ? 'primary' : 'default'}
                  onClick={() => {
                    setSelectedDossierId(d.id)
                    setDraftEdits(null)
                    setSelectedMapKey(null)
                  }}
                >
                  {d.anchor_query} ({d.status})
                </Button>
              ))}
            </div>

            {activeDossier && activeContent && (
              <div className="panel">
                <div className="row" style={{ justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '0.5rem' }}>
                  <div>
                    <h3 style={{ margin: 0 }}>{activeDossier.anchor_query}</h3>
                    <p className="muted" style={{ margin: '0.2rem 0 0' }}>
                      {activeDossier.era_genre_brief || 'Contemporary setting'}
                    </p>
                  </div>
                  <div className="row" style={{ gap: '0.4rem', flexWrap: 'wrap' }}>
                    <Badge tone={STATUS_TONE[activeDossier.status] ?? 'neutral'}>
                      {activeDossier.status}
                    </Badge>
                    <Badge tone="neutral">{activeDossier.parallelism_mode.replace('_', ' ')}</Badge>
                    <Badge tone="neutral">{activeDossier.effort}</Badge>
                  </div>
                </div>

                {activeContent.summary && (
                  <p style={{ marginTop: '0.75rem' }}>{activeContent.summary}</p>
                )}

                {notices.length > 0 && (
                  <div className="muted" style={{ marginBottom: '0.75rem' }}>
                    {notices.map((n, idx) => (
                      <p key={idx} style={{ margin: '0.2rem 0' }}>{n}</p>
                    ))}
                  </div>
                )}

                {/* Schematic SVG District & Route Map */}
                {mappedPlaces.length > 0 && (
                  <div style={{ marginTop: '1rem' }}>
                    <h4>Schematic district and route map</h4>
                    <p className="muted" style={{ marginTop: 0, fontSize: '0.9rem' }}>
                      Relative layout and travel routes computed from real coordinates
                      {activeDossier.parallelism_mode === 'fictional_parallel'
                        ? ' (rotated for your fictional parallel).'
                        : '.'}
                    </p>
                    <div style={{ border: '1px solid var(--border)', borderRadius: '8px', padding: '0.5rem', background: 'var(--bg-subtle, #faf8f5)' }}>
                      <svg
                        viewBox="0 0 640 340"
                        role="img"
                        aria-label={`Schematic district and route map for ${activeDossier.anchor_query}`}
                        style={{ width: '100%', height: 'auto', display: 'block' }}
                      >
                        {distances.map((dist, idx) => {
                          const fromP = placeByKey.get(dist.from_key)
                          const toP = placeByKey.get(dist.to_key)
                          if (
                            !fromP || !toP ||
                            fromP.norm_x == null || fromP.norm_y == null ||
                            toP.norm_x == null || toP.norm_y == null
                          ) {
                            return null
                          }
                          const x1 = fromP.norm_x * 640
                          const y1 = fromP.norm_y * 340
                          const x2 = toP.norm_x * 640
                          const y2 = toP.norm_y * 340
                          return (
                            <g key={`${dist.from_key}-${dist.to_key}-${idx}`}>
                              <line
                                x1={x1}
                                y1={y1}
                                x2={x2}
                                y2={y2}
                                stroke="currentColor"
                                strokeOpacity={0.25}
                                strokeWidth={1.5}
                                strokeDasharray="4 4"
                              />
                              <text
                                x={(x1 + x2) / 2}
                                y={(y1 + y2) / 2 - 4}
                                fontSize="10"
                                textAnchor="middle"
                                fill="currentColor"
                                opacity={0.65}
                              >
                                {Math.round(dist.estimated_minutes)}m
                              </text>
                            </g>
                          )
                        })}
                        {mappedPlaces.map((p) => {
                          const cx = (p.norm_x ?? 0.5) * 640
                          const cy = (p.norm_y ?? 0.5) * 340
                          const isSelected = inspectedPlace?.key === p.key
                          return (
                            <g
                              key={p.key}
                              style={{ cursor: 'pointer' }}
                              onClick={() => setSelectedMapKey(p.key)}
                            >
                              <circle
                                cx={cx}
                                cy={cy}
                                r={isSelected ? 10 : 7}
                                fill={isSelected ? 'var(--accent, #9a4d2c)' : 'var(--ink, #2a241f)'}
                                opacity={p.selected === false ? 0.35 : 0.9}
                              />
                              <text
                                x={cx}
                                y={cy + 20}
                                fontSize="12"
                                fontWeight={isSelected ? 700 : 500}
                                textAnchor="middle"
                                fill="currentColor"
                              >
                                {activeDossier.parallelism_mode === 'real_world'
                                  ? p.real_world_name
                                  : p.fictional_name}
                              </text>
                            </g>
                          )
                        })}
                      </svg>
                    </div>
                    {inspectedPlace && (
                      <div style={{ marginTop: '0.5rem', fontSize: '0.92rem' }}>
                        <strong>
                          {activeDossier.parallelism_mode === 'real_world'
                            ? inspectedPlace.real_world_name
                            : inspectedPlace.fictional_name}
                        </strong>{' '}
                        {activeDossier.parallelism_mode !== 'real_world' && (
                          <span className="muted">(parallel of {inspectedPlace.real_world_name})</span>
                        )}{' '}
                        — {inspectedPlace.summary || inspectedPlace.kind}
                        {inspectedPlace.canon_entity_id && (
                          <>
                            {' · '}
                            <Link to={`${base}/entries/${inspectedPlace.canon_entity_id}`}>
                              Open entry
                            </Link>
                          </>
                        )}
                      </div>
                    )}
                  </div>
                )}

                {/* Curatable Places & Real<->Fictional Mappings */}
                <div style={{ marginTop: '1.25rem' }}>
                  <div className="row" style={{ justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '0.5rem' }}>
                    <h4 style={{ margin: 0 }}>Places and parallel names ({filteredPlaces.length})</h4>
                    <div className="row" role="group" aria-label="Filter by source tier" style={{ gap: '0.35rem' }}>
                      {(['all', 'gazetteer', 'historical', 'local_lore'] as const).map((tier) => (
                        <Button
                          key={tier}
                          size="sm"
                          variant={tierFilter === tier ? 'primary' : 'ghost'}
                          onClick={() => setTierFilter(tier)}
                        >
                          {tier === 'all' ? 'All tiers' : TIER_META[tier].label}
                        </Button>
                      ))}
                    </div>
                  </div>
                  <div style={{ display: 'grid', gap: '0.6rem', marginTop: '0.6rem' }}>
                    {filteredPlaces.map((place) => {
                      const tier = TIER_META[place.reliability_tier ?? 'gazetteer'] ?? TIER_META.gazetteer
                      return (
                        <div
                          key={place.key}
                          style={{
                            border: '1px solid var(--border)',
                            borderRadius: '6px',
                            padding: '0.65rem',
                          }}
                        >
                          <div className="row" style={{ justifyContent: 'space-between', alignItems: 'center', gap: '0.5rem', flexWrap: 'wrap' }}>
                            <label className="row" style={{ gap: '0.45rem', alignItems: 'center' }}>
                              <input
                                type="checkbox"
                                checked={place.selected !== false}
                                disabled={!canWrite}
                                onChange={(e) =>
                                  updateDraftContent((prev) => ({
                                    ...prev,
                                    places: (prev.places ?? []).map((item) =>
                                      item.key === place.key
                                        ? { ...item, selected: e.target.checked }
                                        : item,
                                    ),
                                  }))
                                }
                              />
                              <strong>{place.real_world_name}</strong>
                              <span className="muted">({place.kind ?? 'district'})</span>
                            </label>
                            <Badge tone={tier.tone}>{tier.label}</Badge>
                          </div>
                          {activeDossier.parallelism_mode !== 'real_world' && (
                            <div style={{ marginTop: '0.45rem' }}>
                              <label style={{ fontSize: '0.85rem' }}>
                                Story name:{' '}
                                <input
                                  type="text"
                                  aria-label={`Story name for ${place.real_world_name}`}
                                  value={place.fictional_name}
                                  disabled={!canWrite}
                                  onChange={(e) =>
                                    updateDraftContent((prev) => ({
                                      ...prev,
                                      places: (prev.places ?? []).map((item) =>
                                        item.key === place.key
                                          ? { ...item, fictional_name: e.target.value }
                                          : item,
                                      ),
                                    }))
                                  }
                                />
                              </label>
                            </div>
                          )}
                          {place.summary && (
                            <p className="muted" style={{ margin: '0.35rem 0 0', fontSize: '0.9rem' }}>
                              {place.summary}
                            </p>
                          )}
                        </div>
                      )
                    })}
                  </div>
                </div>

                {factions.length > 0 && (
                  <div style={{ marginTop: '1rem' }}>
                    <h4>Institutions and groups ({factions.length})</h4>
                    <ul>
                      {factions.map((f) => (
                        <li key={f.key}>
                          <strong>
                            {activeDossier.parallelism_mode === 'real_world'
                              ? f.real_world_name
                              : `${f.fictional_name} (from ${f.real_world_name})`}
                          </strong>{' '}
                          — {f.summary}
                        </li>
                      ))}
                    </ul>
                  </div>
                )}

                {events.length > 0 && (
                  <div style={{ marginTop: '1rem' }}>
                    <h4>Historical milestones ({events.length})</h4>
                    <ul>
                      {events.map((ev) => (
                        <li key={ev.key}>
                          <strong>
                            {activeDossier.parallelism_mode === 'real_world'
                              ? ev.real_world_name
                              : ev.fictional_name}
                          </strong>
                          {ev.era_label ? ` (${ev.era_label})` : ''} — {ev.summary}
                        </li>
                      ))}
                    </ul>
                  </div>
                )}

                {cultureNotes.length > 0 && (
                  <div style={{ marginTop: '1rem' }}>
                    <h4>Atmosphere and local lore ({cultureNotes.length})</h4>
                    <ul>
                      {cultureNotes.map((cn) => (
                        <li key={cn.key}>
                          <strong>{cn.title}</strong>: {cn.content}
                        </li>
                      ))}
                    </ul>
                  </div>
                )}

                {manualExcerpts.length > 0 && (
                  <div style={{ marginTop: '1rem' }}>
                    <h4>Pasted author excerpts ({manualExcerpts.length})</h4>
                    <ul>
                      {manualExcerpts.map((ex) => (
                        <li key={ex.id}>
                          <strong>{ex.title}</strong> ({ex.source_label}): {ex.content}
                        </li>
                      ))}
                    </ul>
                  </div>
                )}

                {citations.length > 0 && (
                  <div style={{ marginTop: '1rem' }}>
                    <h4>Citations ({citations.length})</h4>
                    <ul>
                      {citations.map((c, idx) => (
                        <li key={`${c.url}-${idx}`}>
                          <a href={c.url} target="_blank" rel="noreferrer">
                            {c.title || c.url}
                          </a>{' '}
                          <span className="muted">({c.provider})</span>
                        </li>
                      ))}
                    </ul>
                  </div>
                )}

                {canWrite && (
                  <div className="row" style={{ gap: '0.5rem', marginTop: '1.25rem', flexWrap: 'wrap' }}>
                    {draftEdits?.dossierId === activeDossier.id && (
                      <Button
                        disabled={saveEditsMut.isPending}
                        onClick={() =>
                          saveEditsMut.mutate({
                            dossierId: activeDossier.id,
                            content: draftEdits.content,
                          })
                        }
                      >
                        {saveEditsMut.isPending ? 'Saving…' : 'Save dossier edits'}
                      </Button>
                    )}
                    <Button
                      variant="primary"
                      disabled={seedReviewMut.isPending || activeDossier.status === 'queued' || activeDossier.status === 'running'}
                      onClick={() => seedReviewMut.mutate(activeDossier.id)}
                    >
                      {seedReviewMut.isPending ? 'Sending…' : 'Send to Review'}
                    </Button>
                    <Button
                      disabled={seedVisualsMut.isPending || activeDossier.status === 'queued' || activeDossier.status === 'running'}
                      onClick={() => seedVisualsMut.mutate(activeDossier.id)}
                    >
                      {seedVisualsMut.isPending ? 'Seeding…' : 'Seed visual cues'}
                    </Button>
                  </div>
                )}
              </div>
            )}
          </>
        )}
      </section>
    </div>
  )
}
