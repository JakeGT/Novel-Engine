import { useState } from 'react'
import type { components } from '../../api/schema'
import { Badge, Button } from '../ui'
import { SchematicDistrictMap } from './SchematicDistrictMap'

type Schemas = components['schemas']
type WorldDossier = Schemas['WorldDossierModel']
type WorldDossierContent = Schemas['WorldDossierContent']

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

const STATUS_LABEL: Record<string, string> = {
  queued: 'Queued',
  running: 'Researching',
  draft: 'Draft ready',
  seeded: 'Sent to Review',
  cancelled: 'Cancelled',
  failed: 'Failed',
}

const PARALLELISM_LABEL: Record<string, string> = {
  real_world: 'Real-world',
  fictional_parallel: 'Fictional parallel',
  loose_inspiration: 'Loose inspiration',
}

const SAFE_URL_RE = /^https?:\/\//i

interface Props {
  dossier: WorldDossier
  content: WorldDossierContent
  isDirty: boolean
  canWrite: boolean
  saving: boolean
  seedingReview: boolean
  seedingVisuals: boolean
  base: string
  onUpdateContent: (updater: (prev: WorldDossierContent) => WorldDossierContent) => void
  onSaveEdits: () => void
  onSeedReview: () => void
  onSeedVisuals: () => void
}

export function DossierViewer({
  dossier,
  content,
  isDirty,
  canWrite,
  saving,
  seedingReview,
  seedingVisuals,
  base,
  onUpdateContent,
  onSaveEdits,
  onSeedReview,
  onSeedVisuals,
}: Props) {
  const [selectedMapKey, setSelectedMapKey] = useState<string | null>(null)
  const [tierFilter, setTierFilter] = useState<'all' | 'gazetteer' | 'historical' | 'local_lore'>('all')

  const places = content.places ?? []
  const factions = content.factions ?? []
  const events = content.events ?? []
  const distances = content.distances ?? []
  const cultureNotes = content.culture_notes ?? []
  const citations = content.citations ?? []
  const manualExcerpts = content.manual_excerpts ?? []
  const notices = content.notices ?? []

  const filteredPlaces =
    tierFilter === 'all' ? places : places.filter((p) => p.reliability_tier === tierFilter)
  const isInFlight = dossier.status === 'queued' || dossier.status === 'running'
  const canSeed = dossier.status === 'draft' || dossier.status === 'seeded'
  const editableNow = canWrite && !isInFlight && !saving

  return (
    <div className="panel stack">
      <div className="row spread">
        <div>
          <h3 style={{ margin: 0 }}>{dossier.anchor_query}</h3>
          <p className="muted small" style={{ marginTop: '0.2rem' }}>
            {dossier.era_genre_brief || 'Contemporary setting'}
          </p>
        </div>
        <div className="actions">
          <Badge tone={STATUS_TONE[dossier.status] ?? 'neutral'}>
            {STATUS_LABEL[dossier.status] ?? dossier.status}
          </Badge>
          <Badge tone="neutral">
            {PARALLELISM_LABEL[dossier.parallelism_mode] ?? dossier.parallelism_mode}
          </Badge>
          <Badge tone="neutral">{dossier.effort}</Badge>
        </div>
      </div>

      {content.summary && <p>{content.summary}</p>}

      {notices.length > 0 && (
        <div className="muted small stack tight">
          {notices.map((n, idx) => (
            <p key={idx}>{n}</p>
          ))}
        </div>
      )}

      <SchematicDistrictMap
        anchorQuery={dossier.anchor_query}
        parallelismMode={dossier.parallelism_mode}
        places={places}
        distances={distances}
        selectedMapKey={selectedMapKey}
        base={base}
        onSelectPlace={setSelectedMapKey}
      />

      <div className="stack tight">
        <div className="row spread">
          <h4 style={{ margin: 0 }}>Places and parallel names ({filteredPlaces.length})</h4>
          <div className="actions" role="group" aria-label="Filter by source tier">
            {(['all', 'gazetteer', 'historical', 'local_lore'] as const).map((tier) => (
              <Button
                key={tier}
                size="sm"
                variant={tierFilter === tier ? 'primary' : 'ghost'}
                aria-pressed={tierFilter === tier}
                onClick={() => setTierFilter(tier)}
              >
                {tier === 'all' ? 'All tiers' : TIER_META[tier].label}
              </Button>
            ))}
          </div>
        </div>
        <div className="stack tight">
          {filteredPlaces.map((place) => {
            const tier = TIER_META[place.reliability_tier ?? 'gazetteer'] ?? TIER_META.gazetteer
            return (
              <div
                key={place.key}
                style={{
                  border: '1px solid var(--line)',
                  borderRadius: 'var(--radius-m)',
                  padding: '0.65rem 0.85rem',
                }}
              >
                <div className="row spread">
                  <label className="check">
                    <input
                      type="checkbox"
                      checked={place.selected !== false}
                      disabled={!editableNow}
                      onChange={(e) =>
                        onUpdateContent((prev) => ({
                          ...prev,
                          places: (prev.places ?? []).map((item) =>
                            item.key === place.key
                              ? { ...item, selected: e.target.checked }
                              : item,
                          ),
                        }))
                      }
                    />
                    <span>
                      <strong>{place.real_world_name}</strong>{' '}
                      <span className="muted">({place.kind ?? 'district'})</span>
                    </span>
                  </label>
                  <Badge tone={tier.tone}>{tier.label}</Badge>
                </div>
                {dossier.parallelism_mode !== 'real_world' && (
                  <div style={{ marginTop: '0.45rem' }}>
                    <label className="small">
                      Story name:{' '}
                      <input
                        type="text"
                        maxLength={140}
                        aria-label={`Story name for ${place.real_world_name}`}
                        value={place.fictional_name}
                        disabled={!editableNow}
                        onChange={(e) =>
                          onUpdateContent((prev) => ({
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
                  <p className="muted small" style={{ marginTop: '0.35rem' }}>
                    {place.summary}
                  </p>
                )}
              </div>
            )
          })}
        </div>
      </div>

      {factions.length > 0 && (
        <div className="stack tight">
          <h4>Institutions and groups ({factions.length})</h4>
          <ul className="stack tight">
            {factions.map((f) => (
              <li key={f.key}>
                <strong>
                  {dossier.parallelism_mode === 'real_world'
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
        <div className="stack tight">
          <h4>Historical milestones ({events.length})</h4>
          <ul className="stack tight">
            {events.map((ev) => (
              <li key={ev.key}>
                <strong>
                  {dossier.parallelism_mode === 'real_world'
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
        <div className="stack tight">
          <h4>Atmosphere and local lore ({cultureNotes.length})</h4>
          <ul className="stack tight">
            {cultureNotes.map((cn) => (
              <li key={cn.key}>
                <strong>{cn.title}</strong>: {cn.content}
              </li>
            ))}
          </ul>
        </div>
      )}

      {manualExcerpts.length > 0 && (
        <div className="stack tight">
          <h4>Pasted author excerpts ({manualExcerpts.length})</h4>
          <ul className="stack tight">
            {manualExcerpts.map((ex) => (
              <li key={ex.id}>
                <strong>{ex.title}</strong> ({ex.source_label}): {ex.content}
              </li>
            ))}
          </ul>
        </div>
      )}

      {citations.length > 0 && (
        <div className="stack tight">
          <h4>Citations ({citations.length})</h4>
          <ul className="stack tight">
            {citations.map((c, idx) => (
              <li key={`${c.url}-${idx}`}>
                {SAFE_URL_RE.test(c.url) ? (
                  <a href={c.url} target="_blank" rel="noopener noreferrer">
                    {c.title || c.url}
                  </a>
                ) : (
                  <span>{c.title || c.url}</span>
                )}{' '}
                <span className="muted small">({c.provider})</span>
              </li>
            ))}
          </ul>
        </div>
      )}

      {canWrite && (
        <div className="stack tight">
          <div className="actions">
            {isDirty && (
              <Button disabled={saving || isInFlight} onClick={onSaveEdits}>
                {saving ? 'Saving…' : 'Save dossier edits'}
              </Button>
            )}
            <Button
              variant="primary"
              disabled={seedingReview || !canSeed || isDirty}
              onClick={onSeedReview}
            >
              {seedingReview ? 'Sending…' : 'Send to Review'}
            </Button>
            <Button
              disabled={seedingVisuals || !canSeed}
              onClick={onSeedVisuals}
            >
              {seedingVisuals ? 'Seeding…' : 'Seed visual cues'}
            </Button>
          </div>
          {isDirty && (
            <p className="hint">Save your dossier edits before sending them to Review.</p>
          )}
        </div>
      )}
    </div>
  )
}
