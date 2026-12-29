import { useState } from 'react'
import type { components } from '../../api/schema'
import { SendPreview } from '../SendPreview'
import { Button, Field, ReadOnlyNotice } from '../ui'

type Schemas = components['schemas']
export type ParallelismMode = Schemas['ParallelismMode']
export type ResearchEffort = Schemas['ResearchEffort']
export type TravelMode = 'walking' | 'coach' | 'rail' | 'car'

export interface StagedExcerpt {
  title: string
  source_label: string
  content: string
}

export interface WorldBuilderValues {
  anchorQuery: string
  eraGenreBrief: string
  parallelism: ParallelismMode
  effort: ResearchEffort
  travelMode: TravelMode
  drillDownEntityId: string
  drillFocus: string
  stagedExcerpts: StagedExcerpt[]
}

const MAX_MANUAL_EXCERPTS = 12
const MAX_EXCERPT_CHARS = 4000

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

interface Props {
  canWrite: boolean
  researchEnabled: boolean
  parallelMappings: Schemas['ParallelMappingModel'][]
  estimate: Schemas['EstimateDossierModel'] | undefined
  estimating: boolean
  starting: boolean
  onEstimate: (values: WorldBuilderValues) => void
  onStart: (values: WorldBuilderValues, onResetExcerpts: () => void) => void
}

export function WorldBuilderForm({
  canWrite,
  researchEnabled,
  parallelMappings,
  estimate,
  estimating,
  starting,
  onEstimate,
  onStart,
}: Props) {
  const [anchorQuery, setAnchorQuery] = useState('')
  const [eraGenreBrief, setEraGenreBrief] = useState('')
  const [parallelism, setParallelism] = useState<ParallelismMode>('fictional_parallel')
  const [effort, setEffort] = useState<ResearchEffort>('quick')
  const [travelMode, setTravelMode] = useState<TravelMode>('walking')
  const [drillDownEntityId, setDrillDownEntityId] = useState('')
  const [drillFocus, setDrillFocus] = useState('')
  const [showExcerptDrawer, setShowExcerptDrawer] = useState(false)
  const [excerptTitle, setExcerptTitle] = useState('')
  const [excerptSource, setExcerptSource] = useState('pasted local notes')
  const [excerptBody, setExcerptBody] = useState('')
  const [stagedExcerpts, setStagedExcerpts] = useState<StagedExcerpt[]>([])

  if (!canWrite) {
    return (
      <section className="panel" aria-label="Start world research">
        <ReadOnlyNotice canWrite={canWrite} />
      </section>
    )
  }

  const values: WorldBuilderValues = {
    anchorQuery,
    eraGenreBrief,
    parallelism,
    effort,
    travelMode,
    drillDownEntityId,
    drillFocus,
    stagedExcerpts,
  }

  const canQuery = Boolean(anchorQuery.trim()) || Boolean(drillDownEntityId)
  const canStart = researchEnabled && canQuery
  const atExcerptLimit = stagedExcerpts.length >= MAX_MANUAL_EXCERPTS

  const addStagedExcerpt = () => {
    if (!excerptTitle.trim() || !excerptBody.trim() || atExcerptLimit) return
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

  return (
    <section className="panel stack" aria-label="Start world research">
      <h2 style={{ marginTop: 0 }}>Guided world builder</h2>
      <div className="grid-2">
        <Field
          label="Real-world anchor place"
          hint="City, town, coast, or region — for example Exeter, Devon or Bristol, UK."
        >
          {(props) => (
            <input
              {...props}
              type="text"
              maxLength={240}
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
              maxLength={500}
              placeholder="e.g. 1840s gaslamp harbour mystery"
              value={eraGenreBrief}
              onChange={(e) => setEraGenreBrief(e.target.value)}
            />
          )}
        </Field>
      </div>

      {parallelMappings.length > 0 && (
        <div className="grid-2">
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
                  maxLength={240}
                  placeholder="e.g. 1840s docks and warehouses"
                  value={drillFocus}
                  onChange={(e) => setDrillFocus(e.target.value)}
                />
              )}
            </Field>
          )}
        </div>
      )}

      <div className="stack tight">
        <span className="field-label">Parallelism dial</span>
        <div className="actions" role="group" aria-label="Parallelism mode">
          {PARALLELISM_OPTIONS.map((opt) => (
            <Button
              key={opt.value}
              size="sm"
              variant={parallelism === opt.value ? 'primary' : 'default'}
              aria-pressed={parallelism === opt.value}
              onClick={() => setParallelism(opt.value)}
            >
              {opt.label}
            </Button>
          ))}
        </div>
        <p className="muted small">
          {PARALLELISM_OPTIONS.find((o) => o.value === parallelism)?.help}
        </p>
      </div>

      <div className="grid-2">
        <div className="stack tight">
          <span className="field-label">Research effort</span>
          <div className="actions" role="group" aria-label="Research effort">
            {EFFORT_OPTIONS.map((opt) => (
              <Button
                key={opt.value}
                size="sm"
                variant={effort === opt.value ? 'primary' : 'default'}
                aria-pressed={effort === opt.value}
                onClick={() => setEffort(opt.value)}
              >
                {opt.label}
              </Button>
            ))}
          </div>
          <p className="muted small">
            {EFFORT_OPTIONS.find((o) => o.value === effort)?.help}
          </p>
        </div>
        <Field label="Default travel pace">
          {(props) => (
            <select
              {...props}
              value={travelMode}
              onChange={(e) => setTravelMode(e.target.value as TravelMode)}
            >
              <option value="walking">On foot (walking)</option>
              <option value="coach">Horse / carriage (coach)</option>
              <option value="rail">Steam / rail</option>
              <option value="car">Motor car</option>
            </select>
          )}
        </Field>
      </div>

      <div className="stack tight">
        <div>
          <Button
            size="sm"
            variant="ghost"
            aria-expanded={showExcerptDrawer}
            onClick={() => setShowExcerptDrawer((v) => !v)}
          >
            {showExcerptDrawer
              ? 'Hide pasted notes'
              : `Attach pasted local notes (${stagedExcerpts.length}/${MAX_MANUAL_EXCERPTS})`}
          </Button>
        </div>
        {showExcerptDrawer && (
          <div className="panel stack tight">
            <p className="muted small">
              Paste excerpts from private local history groups, interviews, or field notes. They are
              tagged as Local lore and never scraped from login-walled sites.
            </p>
            <div className="grid-2">
              <Field label="Excerpt title">
                {(props) => (
                  <input
                    {...props}
                    type="text"
                    maxLength={140}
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
                    maxLength={140}
                    value={excerptSource}
                    onChange={(e) => setExcerptSource(e.target.value)}
                  />
                )}
              </Field>
            </div>
            <Field label="Pasted text" hint={`Up to ${MAX_EXCERPT_CHARS.toLocaleString()} characters per excerpt.`}>
              {(props) => (
                <textarea
                  {...props}
                  rows={3}
                  maxLength={MAX_EXCERPT_CHARS}
                  placeholder="Paste street slang, local rivalries, or sensory details…"
                  value={excerptBody}
                  onChange={(e) => setExcerptBody(e.target.value)}
                />
              )}
            </Field>
            <div className="actions">
              <Button
                size="sm"
                onClick={addStagedExcerpt}
                disabled={!excerptTitle.trim() || !excerptBody.trim() || atExcerptLimit}
              >
                {atExcerptLimit ? `Limit reached (${MAX_MANUAL_EXCERPTS})` : 'Add excerpt'}
              </Button>
            </div>
            {stagedExcerpts.length > 0 && (
              <ul className="stack tight">
                {stagedExcerpts.map((ex, idx) => (
                  <li key={`${ex.title}-${idx}`} className="row spread small">
                    <span>
                      <strong>{ex.title}</strong> ({ex.source_label})
                    </span>
                    <Button
                      size="sm"
                      variant="ghost"
                      aria-label={`Remove excerpt ${ex.title}`}
                      onClick={() =>
                        setStagedExcerpts((prev) => prev.filter((_, i) => i !== idx))
                      }
                    >
                      Remove
                    </Button>
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
      </div>

      {estimate && (
        <div className="panel stack tight" role="status">
          <p>
            <strong>Estimated run:</strong> {estimate.open_data_calls} open-data lookups,{' '}
            {estimate.web_search_queries} web queries, ~{estimate.total_tokens.toLocaleString()}{' '}
            tokens.
          </p>
          {estimate.sending && <SendPreview sending={estimate.sending} compact />}
          {(estimate.notices ?? []).map((n, i) => (
            <p key={i} className="muted small">
              {n}
            </p>
          ))}
        </div>
      )}

      <div className="actions">
        <Button
          disabled={estimating || !canQuery}
          onClick={() => onEstimate(values)}
        >
          {estimating ? 'Estimating…' : 'Estimate cost'}
        </Button>
        <Button
          variant="primary"
          disabled={!canStart || starting}
          onClick={() => onStart(values, () => setStagedExcerpts([]))}
        >
          {starting ? 'Starting…' : 'Start research'}
        </Button>
      </div>
    </section>
  )
}
