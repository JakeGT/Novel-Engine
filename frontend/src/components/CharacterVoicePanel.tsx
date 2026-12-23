import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import {
  api,
  type CanonEntity,
  type SpeechRules,
  type VoiceSample,
} from '../api/client'
import { scopedKey, useProject } from '../project'
import { Badge, Button, ErrorNotice, Field } from './ui'

/**
 * Per-character voice profile, speech examples, zero-token scene dialogue harvesting,
 * and solo/2-character banter auditions (ADR-031, WRT-001).
 */
export function CharacterVoicePanel({
  entity,
  editable,
}: {
  entity: CanonEntity
  editable: boolean
}) {
  const { scope } = useProject()
  const client = useQueryClient()
  const voiceKey = scopedKey(scope, 'character-voice', entity.id)

  const voiceQuery = useQuery({
    queryKey: voiceKey,
    queryFn: () => api.getCharacterVoice(scope, entity.id),
  })
  const charactersQuery = useQuery({
    queryKey: scopedKey(scope, 'entities', 'Character'),
    queryFn: () => api.listEntities(scope, { entity_type: 'Character', limit: 100 }),
    enabled: editable,
  })

  const [rulesDraft, setRulesDraft] = useState<SpeechRules | null>(null)
  const [newLine, setNewLine] = useState('')
  const [newRegister, setNewRegister] = useState('')
  const [newPartner, setNewPartner] = useState('')
  const [newNote, setNewNote] = useState('')
  const [harvestOpen, setHarvestOpen] = useState(false)
  const [auditionOpen, setAuditionOpen] = useState(false)
  const [auditionSituation, setAuditionSituation] = useState('')
  const [auditionPartner, setAuditionPartner] = useState('')
  const [auditionRegisters, setAuditionRegisters] = useState<string[]>(['casual', 'under_pressure'])
  const [savedNotice, setSavedNotice] = useState<string | null>(null)

  const incoming = voiceQuery.data?.active_profile?.speech_rules
  const serverRules: SpeechRules = {
    cadence: incoming?.cadence ?? '',
    vocabulary: incoming?.vocabulary ?? '',
    contractions: incoming?.contractions ?? '',
    verbal_tics: incoming?.verbal_tics ?? '',
    never_does: incoming?.never_does ?? '',
    notes: incoming?.notes ?? '',
  }
  const rules = rulesDraft ?? serverRules
  const rulesDirty = rulesDraft !== null

  const harvestQuery = useQuery({
    queryKey: scopedKey(scope, 'character-voice-harvest', entity.id),
    queryFn: () => api.harvestVoiceSamples(scope, entity.id),
    enabled: harvestOpen,
  })

  const invalidate = () => {
    void client.invalidateQueries({ queryKey: voiceKey })
    void client.invalidateQueries({ queryKey: scopedKey(scope, 'character-voice-harvest', entity.id) })
  }

  const saveRules = useMutation({
    mutationFn: () =>
      api.saveCharacterVoice(scope, entity.id, {
        speech_rules: rules,
        profile_id: voiceQuery.data?.active_profile?.id ?? null,
      }),
    onSuccess: () => {
      setRulesDraft(null)
      setSavedNotice('Voice rules saved.')
      invalidate()
    },
  })

  const addSample = useMutation({
    mutationFn: (payload: {
      line: string
      register_tag?: string
      partner_entity_id?: string | null
      note?: string
      origin?: 'author' | 'harvested'
      source_text_id?: string | null
      version_id?: string | null
    }) => api.addVoiceSample(scope, entity.id, payload),
    onSuccess: () => {
      setNewLine('')
      setNewRegister('')
      setNewPartner('')
      setNewNote('')
      invalidate()
    },
  })

  const updateSample = useMutation({
    mutationFn: ({
      sampleId,
      patch,
    }: {
      sampleId: string
      patch: { status?: 'proposed' | 'kept' | 'discarded'; pinned?: boolean }
    }) => api.updateVoiceSample(scope, sampleId, patch),
    onSuccess: invalidate,
  })

  const removeSample = useMutation({
    mutationFn: (sampleId: string) => api.deleteVoiceSample(scope, sampleId),
    onSuccess: invalidate,
  })

  const audition = useMutation({
    mutationFn: () =>
      api.runVoiceAudition(scope, entity.id, {
        registers: auditionPartner ? ['banter'] : auditionRegisters,
        situation: auditionSituation.trim(),
        partner_entity_id: auditionPartner || null,
      }),
    onSuccess: () => {
      setAuditionSituation('')
      invalidate()
    },
  })

  const samples = voiceQuery.data?.samples ?? []
  const keptSamples = samples.filter((s) => s.status === 'kept')
  const proposedSamples = samples.filter((s) => s.status === 'proposed')
  const otherCharacters = (charactersQuery.data?.items ?? []).filter((c) => c.id !== entity.id)
  const commonRegisters = voiceQuery.data?.common_registers ?? [
    'casual',
    'under_pressure',
    'lying',
    'formal',
    'to_authority',
    'guarded',
    'vulnerable',
    'banter',
  ]

  const setRuleField = (field: keyof SpeechRules, val: string) => {
    setRulesDraft((prev) => ({ ...(prev ?? serverRules), [field]: val }))
    setSavedNotice(null)
  }

  return (
    <section className="card stack" aria-labelledby="char-voice-heading">
      <div className="card-head">
        <div>
          <h2 id="char-voice-heading">Voice &amp; speech samples</h2>
          <p className="muted small">
            Rules and kept dialogue lines for {entity.name}. Active scenes automatically receive
            kept samples so dialogue stays distinct without copying lines verbatim.
          </p>
        </div>
        {editable && (
          <div className="actions">
            <Button size="sm" variant="ghost" onClick={() => setHarvestOpen((open) => !open)}>
              {harvestOpen ? 'Hide scene harvest' : 'Harvest from my scenes'}
            </Button>
            <Button size="sm" icon="spark" onClick={() => setAuditionOpen((open) => !open)}>
              {auditionOpen ? 'Close audition' : 'Audition voice'}
            </Button>
          </div>
        )}
      </div>

      <ErrorNotice error={voiceQuery.error} prefix="Could not load voice profile" />

      <div className="stack tight">
        <div className="two-col">
          <Field label="Cadence &amp; rhythm">
            {(props) => (
              <input
                {...props}
                value={rules.cadence ?? ''}
                readOnly={!editable}
                placeholder="Clipped sentences; interrupts when cornered"
                onChange={(e) => setRuleField('cadence', e.target.value)}
              />
            )}
          </Field>
          <Field label="Vocabulary &amp; diction">
            {(props) => (
              <input
                {...props}
                value={rules.vocabulary ?? ''}
                readOnly={!editable}
                placeholder="Dockyard slang, nautical precision"
                onChange={(e) => setRuleField('vocabulary', e.target.value)}
              />
            )}
          </Field>
          <Field label="Contractions">
            {(props) => (
              <input
                {...props}
                value={rules.contractions ?? ''}
                readOnly={!editable}
                placeholder="Heavy contractions except with magistrates"
                onChange={(e) => setRuleField('contractions', e.target.value)}
              />
            )}
          </Field>
          <Field label="Verbal tics">
            {(props) => (
              <input
                {...props}
                value={rules.verbal_tics ?? ''}
                readOnly={!editable}
                placeholder="Calls rivals 'friend'; repeats numbers"
                onChange={(e) => setRuleField('verbal_tics', e.target.value)}
              />
            )}
          </Field>
        </div>
        <Field label="Never does in speech">
          {(props) => (
            <input
              {...props}
              value={rules.never_does ?? ''}
              readOnly={!editable}
              placeholder="Never apologizes first; never uses flowery metaphors"
              onChange={(e) => setRuleField('never_does', e.target.value)}
            />
          )}
        </Field>
        <Field label="Additional voice notes">
          {(props) => (
            <textarea
              {...props}
              rows={2}
              value={rules.notes ?? ''}
              readOnly={!editable}
              placeholder="Any subtext, silence habits, or register shifts"
              onChange={(e) => setRuleField('notes', e.target.value)}
            />
          )}
        </Field>
        {editable && (
          <div className="actions">
            <Button
              size="sm"
              variant="primary"
              disabled={!rulesDirty || saveRules.isPending}
              onClick={() => saveRules.mutate()}
            >
              {saveRules.isPending ? 'Saving…' : 'Save voice rules'}
            </Button>
            {savedNotice && <span className="hint" role="status">{savedNotice}</span>}
            <ErrorNotice error={saveRules.error} prefix="Could not save voice rules" />
          </div>
        )}
      </div>

      {proposedSamples.length > 0 && editable && (
        <div className="stack tight" aria-label="Staged audition candidates">
          <h3 className="small">Audition candidates (not active until kept)</h3>
          {proposedSamples.map((sample) => (
            <SampleRow
              key={sample.id}
              sample={sample}
              editable={editable}
              onKeep={() => updateSample.mutate({ sampleId: sample.id, patch: { status: 'kept' } })}
              onDiscard={() =>
                updateSample.mutate({ sampleId: sample.id, patch: { status: 'discarded' } })
              }
            />
          ))}
        </div>
      )}

      {auditionOpen && editable && (
        <div className="card quiet stack tight" aria-label="Audition character voice">
          <h3 className="small">Audition {entity.name}’s voice</h3>
          <p className="hint">
            Generate candidate spoken lines (solo or 2-character banter). Candidates stay staged
            until you keep them.
          </p>
          <Field label="Scene partner (optional — enables 2-character banter)">
            {(props) => (
              <select
                {...props}
                value={auditionPartner}
                onChange={(e) => setAuditionPartner(e.target.value)}
              >
                <option value="">Solo audition</option>
                {otherCharacters.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.name}
                  </option>
                ))}
              </select>
            )}
          </Field>
          {!auditionPartner && (
            <fieldset>
              <legend className="small">Registers</legend>
              <div className="actions">
                {commonRegisters.slice(0, 6).map((reg) => {
                  const selected = auditionRegisters.includes(reg)
                  return (
                    <button
                      key={reg}
                      type="button"
                      className="chip"
                      aria-pressed={selected}
                      onClick={() =>
                        setAuditionRegisters((prev) =>
                          selected ? prev.filter((item) => item !== reg) : [...prev, reg],
                        )
                      }
                    >
                      {reg}
                    </button>
                  )
                })}
              </div>
            </fieldset>
          )}
          <Field label="Situation (optional)">
            {(props) => (
              <input
                {...props}
                value={auditionSituation}
                placeholder="Caught checking the customs ledger at midnight"
                onChange={(e) => setAuditionSituation(e.target.value)}
              />
            )}
          </Field>
          <ErrorNotice error={audition.error} prefix="Audition failed" />
          <div className="actions">
            <Button
              size="sm"
              variant="primary"
              icon="spark"
              disabled={audition.isPending}
              onClick={() => audition.mutate()}
            >
              {audition.isPending ? 'Auditioning…' : 'Generate candidate lines'}
            </Button>
          </div>
        </div>
      )}

      {harvestOpen && editable && (
        <div className="card quiet stack tight" aria-label="Harvest dialogue from scenes">
          <h3 className="small">Dialogue spoken by {entity.name} in your scenes (free)</h3>
          {harvestQuery.isPending && <p className="muted small">Scanning scenes…</p>}
          <ErrorNotice error={harvestQuery.error} prefix="Could not scan scenes" />
          {harvestQuery.data && harvestQuery.data.items.length === 0 && (
            <p className="muted small">No clearly attributed lines found yet in saved scenes.</p>
          )}
          {harvestQuery.data?.items.map((item, idx) => (
            <div key={`${item.plan_id}-${idx}`} className="row between" style={{ gap: '0.75rem' }}>
              <div className="small">
                <strong>“{item.line}”</strong>{' '}
                <span className="muted">({item.scene_title})</span>
              </div>
              <Button
                size="sm"
                variant="ghost"
                disabled={item.already_saved || addSample.isPending}
                onClick={() =>
                  addSample.mutate({
                    line: item.line,
                    origin: 'harvested',
                    source_text_id: item.source_text_id ?? null,
                    version_id: item.version_id ?? null,
                  })
                }
              >
                {item.already_saved ? 'Saved' : 'Save sample'}
              </Button>
            </div>
          ))}
        </div>
      )}

      <div className="stack tight">
        <h3 className="small">Kept speech examples ({keptSamples.length})</h3>
        {keptSamples.length === 0 ? (
          <p className="muted small">No speech examples yet. Add one below, harvest from scenes, or run an audition.</p>
        ) : (
          keptSamples.map((sample) => (
            <SampleRow
              key={sample.id}
              sample={sample}
              editable={editable}
              onTogglePin={() =>
                updateSample.mutate({ sampleId: sample.id, patch: { pinned: !sample.pinned } })
              }
              onDelete={() => removeSample.mutate(sample.id)}
            />
          ))
        )}

        {editable && (
          <form
            className="stack tight"
            onSubmit={(event) => {
              event.preventDefault()
              if (!newLine.trim()) return
              addSample.mutate({
                line: newLine.trim(),
                register_tag: newRegister.trim(),
                partner_entity_id: newPartner || null,
                note: newNote.trim(),
                origin: 'author',
              })
            }}
          >
            <Field label="Add a spoken line">
              {(props) => (
                <input
                  {...props}
                  value={newLine}
                  placeholder="Save the speech for the magistrate. Give me the key."
                  onChange={(e) => setNewLine(e.target.value)}
                />
              )}
            </Field>
            <div className="two-col">
              <Field label="Register (optional)">
                {(props) => (
                  <input
                    {...props}
                    list="voice-register-list"
                    value={newRegister}
                    placeholder="under_pressure"
                    onChange={(e) => setNewRegister(e.target.value)}
                  />
                )}
              </Field>
              <Field label="Speaking to (optional)">
                {(props) => (
                  <select
                    {...props}
                    value={newPartner}
                    onChange={(e) => setNewPartner(e.target.value)}
                  >
                    <option value="">Anyone</option>
                    {otherCharacters.map((c) => (
                      <option key={c.id} value={c.id}>
                        {c.name}
                      </option>
                    ))}
                  </select>
                )}
              </Field>
            </div>
            <datalist id="voice-register-list">
              {commonRegisters.map((r) => (
                <option key={r} value={r} />
              ))}
            </datalist>
            <Field label="Why it works (optional)">
              {(props) => (
                <input
                  {...props}
                  value={newNote}
                  placeholder="Short imperative; deflects emotion"
                  onChange={(e) => setNewNote(e.target.value)}
                />
              )}
            </Field>
            <ErrorNotice error={addSample.error} prefix="Could not add sample" />
            <div>
              <Button size="sm" type="submit" disabled={!newLine.trim() || addSample.isPending}>
                {addSample.isPending ? 'Adding…' : 'Add sample'}
              </Button>
            </div>
          </form>
        )}
      </div>
    </section>
  )
}

function SampleRow({
  sample,
  editable,
  onKeep,
  onDiscard,
  onTogglePin,
  onDelete,
}: {
  sample: VoiceSample
  editable: boolean
  onKeep?: () => void
  onDiscard?: () => void
  onTogglePin?: () => void
  onDelete?: () => void
}) {
  return (
    <div className="row between" style={{ gap: '0.75rem', alignItems: 'flex-start' }}>
      <div className="stack tight small">
        <div>
          <strong>“{sample.line}”</strong>
        </div>
        <div className="actions">
          {sample.register_tag && <Badge tone="neutral">{sample.register_tag}</Badge>}
          <Badge tone={sample.status === 'proposed' ? 'warn' : 'accent'}>{sample.origin}</Badge>
          {sample.pinned && <Badge tone="accent">pinned</Badge>}
          {sample.note && <span className="muted">{sample.note}</span>}
        </div>
      </div>
      {editable && (
        <div className="actions">
          {onKeep && (
            <Button size="sm" variant="primary" onClick={onKeep}>
              Keep
            </Button>
          )}
          {onDiscard && (
            <Button size="sm" variant="ghost" onClick={onDiscard}>
              Discard
            </Button>
          )}
          {onTogglePin && (
            <Button size="sm" variant="ghost" onClick={onTogglePin}>
              {sample.pinned ? 'Unpin' : 'Pin'}
            </Button>
          )}
          {onDelete && (
            <Button size="sm" variant="ghost" onClick={onDelete}>
              Remove
            </Button>
          )}
        </div>
      )}
    </div>
  )
}
