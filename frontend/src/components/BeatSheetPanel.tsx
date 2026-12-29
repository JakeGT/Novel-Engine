import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { api, type SceneBeat } from '../api/client'
import { plural } from '../lib/words'
import { scopedKey, useProject } from '../project'
import { Badge, Button, ErrorNotice, Field } from './ui'

function nextBeatId(beats: SceneBeat[]): string {
  let maxNum = 0
  for (const beat of beats) {
    const match = /^beat_(\d+)$/.exec(beat.id)
    if (match) {
      const n = Number(match[1])
      if (Number.isFinite(n) && n > maxNum) maxNum = n
    }
  }
  return `beat_${maxNum + 1}`
}

/**
 * Collapsible persisted editable Scene Beat Sheet in StudioPage (ADR-031, WRT-002).
 * Whole-scene and Continue drafts automatically steer from this beat sheet when saved.
 */
export function BeatSheetPanel({
  planId,
  canWrite,
  words,
  direction,
}: {
  planId: string
  canWrite: boolean
  words: number
  direction: string
}) {
  const { scope } = useProject()
  const client = useQueryClient()
  const key = scopedKey(scope, 'beat-sheet', planId)

  const sheetQuery = useQuery({
    queryKey: key,
    queryFn: () => api.getBeatSheet(scope, planId),
  })

  const [open, setOpen] = useState(false)
  const [draft, setDraft] = useState<{ bridge: string; beats: SceneBeat[] } | null>(null)
  const [statusNote, setStatusNote] = useState<string | null>(null)

  const serverBridge = sheetQuery.data?.opening_bridge ?? ''
  const serverBeats = sheetQuery.data?.beats ?? []
  const bridge = draft ? draft.bridge : serverBridge
  const beats = draft ? draft.beats : serverBeats
  const dirty = draft !== null
  const loading = sheetQuery.isPending

  const save = useMutation({
    mutationFn: () =>
      api.saveBeatSheet(scope, planId, {
        opening_bridge: bridge,
        beats: beats.filter((b) => b.text.trim()),
        show_details: sheetQuery.data?.show_details ?? [],
        keep_silent: sheetQuery.data?.keep_silent ?? [],
      }),
    onSuccess: (saved) => {
      setDraft(null)
      setStatusNote('Beat sheet saved.')
      client.setQueryData(key, saved)
    },
  })

  const generate = useMutation({
    mutationFn: () => api.generateBeatSheet(scope, planId, { words, direction, save: true }),
    onSuccess: (res) => {
      setDraft(null)
      setOpen(true)
      setStatusNote(`Generated ${plural(res.sheet.beats.length, 'beat')}.`)
      client.setQueryData(key, res.sheet)
    },
  })

  const clear = useMutation({
    mutationFn: () => api.deleteBeatSheet(scope, planId),
    onSuccess: () => {
      setDraft(null)
      setStatusNote('Beat sheet cleared.')
      client.setQueryData(key, null)
    },
  })

  const updateDraft = (nextBridge: string, nextBeats: SceneBeat[]) => {
    if (loading) return
    setDraft({ bridge: nextBridge, beats: nextBeats })
    setStatusNote(null)
  }

  const move = (idx: number, delta: number) => {
    const nextIdx = idx + delta
    if (nextIdx < 0 || nextIdx >= beats.length) return
    const copy = [...beats]
    const [picked] = copy.splice(idx, 1)
    copy.splice(nextIdx, 0, picked)
    updateDraft(bridge, copy)
  }

  const updateBeat = (idx: number, patch: Partial<SceneBeat>) => {
    updateDraft(
      bridge,
      beats.map((b, i) => (i === idx ? { ...b, ...patch } : b)),
    )
  }

  const addBeat = () => {
    if (loading) return
    updateDraft(bridge, [
      ...beats,
      { id: nextBeatId(beats), text: '', speaker_registers: {}, status: 'planned' },
    ])
    setOpen(true)
  }

  const plannedCount = beats.filter((b) => b.status === 'planned').length
  const locked = !canWrite || loading || save.isPending || clear.isPending

  return (
    <section className="card quiet stack tight" aria-labelledby="beat-sheet-heading">
      <div className="row spread">
        <div>
          <h2 id="beat-sheet-heading" className="small">
            Scene beat sheet{' '}
            {beats.length > 0 && (
              <Badge tone="neutral">
                {plannedCount}/{beats.length} planned
              </Badge>
            )}
          </h2>
          <p className="hint">
            Editable step-by-step skeleton used by whole-scene and Continue drafting.
          </p>
        </div>
        <div className="actions">
          {canWrite && (
            <Button
              size="sm"
              icon="spark"
              disabled={generate.isPending || loading}
              onClick={() => generate.mutate()}
            >
              {generate.isPending
                ? 'Generating…'
                : beats.length > 0
                  ? 'Regenerate beats'
                  : 'Generate beat sheet'}
            </Button>
          )}
          <Button
            size="sm"
            variant="ghost"
            aria-expanded={open}
            onClick={() => setOpen((v) => !v)}
          >
            {open ? 'Hide' : beats.length > 0 ? 'Edit beats' : 'Write beats'}
          </Button>
        </div>
      </div>

      <ErrorNotice error={sheetQuery.error} prefix="Could not load beat sheet" />
      <ErrorNotice error={generate.error} prefix="Could not generate beat sheet" />
      <ErrorNotice error={clear.error} prefix="Could not clear beat sheet" />

      {open && (
        <div className="stack tight">
          <Field label="Opening bridge (optional)">
            {(props) => (
              <input
                {...props}
                maxLength={1000}
                value={bridge}
                readOnly={locked}
                placeholder="How the scene flows from the previous beat without repeating imagery"
                onChange={(e) => updateDraft(e.target.value, beats)}
              />
            )}
          </Field>

          {beats.length === 0 ? (
            <p className="muted small">No beats yet. Generate one or add your first beat below.</p>
          ) : (
            <ol className="stack tight" style={{ paddingLeft: '1.25rem' }}>
              {beats.map((beat, idx) => (
                <li key={beat.id} className="stack tight">
                  <div className="row" style={{ gap: '0.5rem', alignItems: 'center' }}>
                    <input
                      aria-label={`Beat ${idx + 1}`}
                      maxLength={600}
                      value={beat.text}
                      readOnly={locked}
                      style={{ flex: 1 }}
                      placeholder="Describe what happens in this beat…"
                      onChange={(e) => updateBeat(idx, { text: e.target.value })}
                    />
                    {canWrite && (
                      <>
                        <Button
                          size="sm"
                          variant="ghost"
                          disabled={locked}
                          onClick={() =>
                            updateBeat(idx, {
                              status: beat.status === 'drafted' ? 'planned' : 'drafted',
                            })
                          }
                        >
                          {beat.status === 'drafted' ? 'Drafted' : 'Planned'}
                        </Button>
                        <Button
                          size="sm"
                          variant="ghost"
                          disabled={locked || idx === 0}
                          onClick={() => move(idx, -1)}
                          aria-label={`Move beat ${idx + 1} up`}
                        >
                          ↑
                        </Button>
                        <Button
                          size="sm"
                          variant="ghost"
                          disabled={locked || idx === beats.length - 1}
                          onClick={() => move(idx, 1)}
                          aria-label={`Move beat ${idx + 1} down`}
                        >
                          ↓
                        </Button>
                        <Button
                          size="sm"
                          variant="ghost"
                          disabled={locked}
                          onClick={() => updateDraft(bridge, beats.filter((_, i) => i !== idx))}
                          aria-label={`Remove beat ${idx + 1}`}
                        >
                          ×
                        </Button>
                      </>
                    )}
                  </div>
                </li>
              ))}
            </ol>
          )}

          {canWrite && (
            <div className="actions">
              <Button size="sm" variant="ghost" disabled={locked} onClick={addBeat}>
                Add beat
              </Button>
              <Button
                size="sm"
                variant="primary"
                disabled={!dirty || locked}
                onClick={() => save.mutate()}
              >
                {save.isPending ? 'Saving…' : 'Save beat sheet'}
              </Button>
              {sheetQuery.data && (
                <Button
                  size="sm"
                  variant="ghost"
                  disabled={clear.isPending || save.isPending}
                  onClick={() => clear.mutate()}
                >
                  {clear.isPending ? 'Clearing…' : 'Clear'}
                </Button>
              )}
              {statusNote && (
                <span className="hint" role="status">
                  {statusNote}
                </span>
              )}
              <ErrorNotice error={save.error} prefix="Could not save beat sheet" />
            </div>
          )}
        </div>
      )}
    </section>
  )
}
