import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { api, type CanonEntity, type SpeechRules } from '../api/client'
import { scopedKey, useProject } from '../project'
import { Button, ErrorNotice } from './ui'
import { SpeechRulesForm } from './voices/SpeechRulesForm'
import { VoiceAuditionDrawer } from './voices/VoiceAuditionDrawer'
import { VoiceHarvestDrawer } from './voices/VoiceHarvestDrawer'
import { VoiceSamplesSection } from './voices/VoiceSamplesSection'

const DEFAULT_REGISTERS = [
  'casual',
  'under_pressure',
  'lying',
  'formal',
  'to_authority',
  'guarded',
  'vulnerable',
  'banter',
]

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
  const [harvestOpen, setHarvestOpen] = useState(false)
  const [auditionOpen, setAuditionOpen] = useState(false)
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
    void client.invalidateQueries({
      queryKey: scopedKey(scope, 'character-voice-harvest', entity.id),
    })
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
    onSuccess: invalidate,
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
    mutationFn: (payload: {
      registers: string[]
      situation: string
      partner_entity_id: string | null
    }) => api.runVoiceAudition(scope, entity.id, payload),
    onSuccess: invalidate,
  })

  const samples = voiceQuery.data?.samples ?? []
  const keptSamples = samples.filter((s) => s.status === 'kept')
  const proposedSamples = samples.filter((s) => s.status === 'proposed')
  const otherCharacters = (charactersQuery.data?.items ?? []).filter((c) => c.id !== entity.id)
  const commonRegisters = voiceQuery.data?.common_registers ?? DEFAULT_REGISTERS

  const setRuleField = (field: keyof SpeechRules, val: string) => {
    if (voiceQuery.isPending) return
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
            <Button
              size="sm"
              variant="ghost"
              aria-expanded={harvestOpen}
              onClick={() => setHarvestOpen((open) => !open)}
            >
              {harvestOpen ? 'Hide scene harvest' : 'Harvest from my scenes'}
            </Button>
            <Button
              size="sm"
              icon="spark"
              aria-expanded={auditionOpen}
              onClick={() => setAuditionOpen((open) => !open)}
            >
              {auditionOpen ? 'Close audition' : 'Audition voice'}
            </Button>
          </div>
        )}
      </div>

      <ErrorNotice error={voiceQuery.error} prefix="Could not load voice profile" />

      <SpeechRulesForm
        rules={rules}
        editable={editable}
        loading={voiceQuery.isPending}
        dirty={rulesDirty}
        saving={saveRules.isPending}
        savedNotice={savedNotice}
        error={saveRules.error}
        onChangeField={setRuleField}
        onSave={() => saveRules.mutate()}
      />

      {auditionOpen && editable && (
        <VoiceAuditionDrawer
          entityName={entity.name}
          otherCharacters={otherCharacters}
          commonRegisters={commonRegisters}
          pending={audition.isPending}
          error={audition.error}
          onRun={(payload) => audition.mutate(payload)}
        />
      )}

      {harvestOpen && editable && (
        <VoiceHarvestDrawer
          entityName={entity.name}
          items={harvestQuery.data?.items}
          loading={harvestQuery.isPending}
          saving={addSample.isPending}
          error={harvestQuery.error}
          saveError={addSample.error}
          onSaveHarvested={(item) =>
            addSample.mutate({
              line: item.line,
              origin: 'harvested',
              source_text_id: item.source_text_id ?? null,
              version_id: item.version_id ?? null,
            })
          }
        />
      )}

      <VoiceSamplesSection
        keptSamples={keptSamples}
        proposedSamples={proposedSamples}
        otherCharacters={otherCharacters}
        commonRegisters={commonRegisters}
        editable={editable}
        mutatingSample={updateSample.isPending || removeSample.isPending}
        addingSample={addSample.isPending}
        addError={addSample.error}
        updateError={updateSample.error}
        removeError={removeSample.error}
        onAdd={(payload) => addSample.mutate(payload)}
        onKeep={(sampleId) => updateSample.mutate({ sampleId, patch: { status: 'kept' } })}
        onDiscard={(sampleId) => updateSample.mutate({ sampleId, patch: { status: 'discarded' } })}
        onTogglePin={(sample) =>
          updateSample.mutate({ sampleId: sample.id, patch: { pinned: !sample.pinned } })
        }
        onDelete={(sampleId) => removeSample.mutate(sampleId)}
      />
    </section>
  )
}
