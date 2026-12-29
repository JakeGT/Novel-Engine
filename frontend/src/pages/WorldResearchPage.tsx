import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, type WorldDossier, type WorldDossierContent } from '../api/client'
import type { components } from '../api/schema'
import { Badge, Button, EmptyState, ErrorNotice, Loading } from '../components/ui'
import { DossierViewer } from '../components/world-research/DossierViewer'
import {
  WorldBuilderForm,
  type WorldBuilderValues,
} from '../components/world-research/WorldBuilderForm'
import { newRequestKey } from '../lib/studio'
import { THEME_LABELS } from '../lib/visuals'
import { words } from '../lib/words'
import { scopedKey, useProject } from '../project'

type Schemas = components['schemas']

/**
 * Guided Real-World Research & Parallel Worldbuilding workspace (ADR-032, WLD-001).
 */
export function WorldResearchPage() {
  const { scope, canWrite } = useProject()
  const client = useQueryClient()
  const base = `/projects/${scope.projectId}`

  const requestKeyRef = useRef<string>(newRequestKey())
  const [selectedDossierId, setSelectedDossierId] = useState<string | null>(null)
  const [draftEdits, setDraftEdits] = useState<{
    dossierId: string
    content: WorldDossierContent
  } | null>(null)
  const [seedBanner, setSeedBanner] = useState<Schemas['SeedReviewResponse'] | null>(null)
  const [visualBanner, setVisualBanner] = useState<Schemas['SeedVisualsResponse'] | null>(null)

  const settingsKey = scopedKey(scope, 'research-settings')
  const enabledQuery = useQuery({
    queryKey: settingsKey,
    queryFn: () => api.getProjectResearchSettings(scope),
  })

  const dossiersQuery = useQuery({
    queryKey: scopedKey(scope, 'world-dossiers'),
    queryFn: () => api.listWorldDossiers(scope),
    refetchInterval: (query) => {
      if (query.state.status === 'error') return false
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
    mutationFn: (enabled: boolean) => api.setProjectResearchSettings(scope, enabled),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: settingsKey })
    },
  })

  const estimateMut = useMutation({
    mutationFn: (values: WorldBuilderValues) =>
      api.estimateWorldResearch(scope, {
        anchor_query: values.drillDownEntityId ? values.drillFocus : values.anchorQuery,
        parallelism_mode: values.parallelism,
        effort: values.effort,
        drill_down_entity_id: values.drillDownEntityId || null,
        focus: values.drillFocus,
        manual_excerpts: values.stagedExcerpts,
      }),
  })

  const startMut = useMutation({
    mutationFn: ({ values }: { values: WorldBuilderValues; onResetExcerpts: () => void }) =>
      api.startWorldDossier(
        scope,
        {
          anchor_query: values.drillDownEntityId ? values.drillFocus : values.anchorQuery,
          era_genre_brief: values.eraGenreBrief,
          parallelism_mode: values.parallelism,
          effort: values.effort,
          travel_mode: values.travelMode,
          drill_down_entity_id: values.drillDownEntityId || null,
          focus: values.drillFocus,
          manual_excerpts: values.stagedExcerpts,
        },
        requestKeyRef.current,
      ),
    onSuccess: (res, vars) => {
      requestKeyRef.current = newRequestKey()
      setSelectedDossierId(res.dossier.id)
      setDraftEdits(null)
      vars.onResetExcerpts()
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
      void client.invalidateQueries({ queryKey: scopedKey(scope, 'mutations') })
      void client.invalidateQueries({ queryKey: scopedKey(scope, 'research-notes') })
      void client.invalidateQueries({ queryKey: scopedKey(scope, 'how-long') })
    },
  })

  const seedVisualsMut = useMutation({
    mutationFn: (dossierId: string) => api.seedWorldDossierVisuals(scope, dossierId, {}),
    onSuccess: (res) => {
      setVisualBanner(res)
      void client.invalidateQueries({ queryKey: scopedKey(scope, 'visual-style') })
    },
  })

  const dossiers = dossiersQuery.data?.items ?? []
  const parallelMappings = parallelMapQuery.data?.items ?? []
  const activeDossier: WorldDossier | null =
    dossiers.find((d) => d.id === selectedDossierId) ?? dossiers[0] ?? null
  const isDirty = Boolean(activeDossier && draftEdits?.dossierId === activeDossier.id)
  const activeContent: WorldDossierContent | null =
    activeDossier == null
      ? null
      : draftEdits?.dossierId === activeDossier.id
        ? draftEdits.content
        : activeDossier.content

  const updateDraftContent = (updater: (prev: WorldDossierContent) => WorldDossierContent) => {
    if (!activeDossier || !activeContent) return
    setDraftEdits({ dossierId: activeDossier.id, content: updater(activeContent) })
  }

  const researchEnabled = enabledQuery.data?.enabled ?? false

  return (
    <div className="stack">
      <div className="page-head">
        <div>
          <h1>World research</h1>
          <p className="lede">
            Ground your setting in a real place, adapt geography and travel times for a fictional
            parallel, or gather local texture before sending a reviewed batch to your story bible.
          </p>
        </div>
        {canWrite && (
          <div className="actions">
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
        <div className="panel">
          <p className="muted">
            Web research is opt-in per story. Turn it on above to look up open geographic and
            encyclopedic data (works even with no search key on Quick effort).
          </p>
        </div>
      )}

      <ErrorNotice error={enabledQuery.error} prefix="Could not load web research setting" />
      <ErrorNotice error={dossiersQuery.error} prefix="Could not load world dossiers" />
      <ErrorNotice error={parallelMapQuery.error} prefix="Could not load parallel place links" />
      <ErrorNotice
        error={
          toggleEnabled.error ??
          estimateMut.error ??
          startMut.error ??
          saveEditsMut.error ??
          seedReviewMut.error ??
          seedVisualsMut.error
        }
      />

      <WorldBuilderForm
        canWrite={canWrite}
        researchEnabled={researchEnabled}
        parallelMappings={parallelMappings}
        estimate={estimateMut.data}
        estimating={estimateMut.isPending}
        starting={startMut.isPending}
        onEstimate={(values) => estimateMut.mutate(values)}
        onStart={(values, onResetExcerpts) => startMut.mutate({ values, onResetExcerpts })}
      />

      {seedBanner && (
        <div className="panel" role="status">
          <strong>Sent to your review queue:</strong> {seedBanner.operations_count} proposed changes,{' '}
          {seedBanner.notes_saved} cited notes saved, and {seedBanner.mappings_saved} parallel links
          recorded. <Link to={`${base}/review/${seedBanner.proposal_id}`}>Open in Review</Link>
        </div>
      )}

      {visualBanner && (
        <div className="panel stack tight" role="status">
          <p>
            <strong>Visual cues applied</strong> ({THEME_LABELS[visualBanner.theme_id] ?? words(visualBanner.theme_id)}).
          </p>
          {visualBanner.negative_guidance && (
            <p className="muted small">Avoid cues: {visualBanner.negative_guidance}</p>
          )}
          {(visualBanner.prompt_seeds ?? []).length > 0 && (
            <ul className="stack tight small">
              {(visualBanner.prompt_seeds ?? []).map((seed) => (
                <li key={seed}>{seed}</li>
              ))}
            </ul>
          )}
        </div>
      )}

      <section className="stack" aria-label="Saved world dossiers">
        <h2>World dossiers</h2>
        {dossiersQuery.isLoading ? (
          <Loading>Loading world dossiers…</Loading>
        ) : dossiers.length === 0 ? (
          <EmptyState title="No world dossiers yet">
            Search a real city or region above to gather districts, travel times, history, and
            atmosphere.
          </EmptyState>
        ) : (
          <>
            <div className="actions" role="group" aria-label="Choose a dossier">
              {dossiers.map((d) => (
                <Button
                  key={d.id}
                  size="sm"
                  variant={activeDossier?.id === d.id ? 'primary' : 'default'}
                  aria-pressed={activeDossier?.id === d.id}
                  onClick={() => {
                    setSelectedDossierId(d.id)
                    setDraftEdits(null)
                  }}
                >
                  {d.anchor_query} ({words(d.status).toLowerCase()})
                </Button>
              ))}
            </div>

            {activeDossier && activeContent && (
              <DossierViewer
                key={activeDossier.id}
                dossier={activeDossier}
                content={activeContent}
                isDirty={isDirty}
                canWrite={canWrite}
                saving={saveEditsMut.isPending}
                seedingReview={seedReviewMut.isPending}
                seedingVisuals={seedVisualsMut.isPending}
                base={base}
                onUpdateContent={updateDraftContent}
                onSaveEdits={() =>
                  draftEdits &&
                  saveEditsMut.mutate({
                    dossierId: activeDossier.id,
                    content: draftEdits.content,
                  })
                }
                onSeedReview={() => seedReviewMut.mutate(activeDossier.id)}
                onSeedVisuals={() => seedVisualsMut.mutate(activeDossier.id)}
              />
            )}
          </>
        )}
      </section>
    </div>
  )
}
