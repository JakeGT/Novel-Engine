import { useId, useState } from 'react'
import type { CanonEntity, VoiceSample } from '../../api/client'
import { words } from '../../lib/words'
import { Badge, Button, ErrorNotice, Field } from '../ui'
import { ORIGIN_LABELS, formatRegister } from './registerLabel'

interface Props {
  keptSamples: VoiceSample[]
  proposedSamples: VoiceSample[]
  otherCharacters: CanonEntity[]
  commonRegisters: string[]
  editable: boolean
  mutatingSample: boolean
  addingSample: boolean
  addError: unknown
  updateError: unknown
  removeError: unknown
  onAdd: (payload: {
    line: string
    register_tag?: string
    partner_entity_id?: string | null
    note?: string
    origin?: 'author'
  }) => void
  onKeep: (sampleId: string) => void
  onDiscard: (sampleId: string) => void
  onTogglePin: (sample: VoiceSample) => void
  onDelete: (sampleId: string) => void
}

export function VoiceSamplesSection({
  keptSamples,
  proposedSamples,
  otherCharacters,
  commonRegisters,
  editable,
  mutatingSample,
  addingSample,
  addError,
  updateError,
  removeError,
  onAdd,
  onKeep,
  onDiscard,
  onTogglePin,
  onDelete,
}: Props) {
  const registerListId = useId()
  const [newLine, setNewLine] = useState('')
  const [newRegister, setNewRegister] = useState('')
  const [newPartner, setNewPartner] = useState('')
  const [newNote, setNewNote] = useState('')

  return (
    <div className="stack">
      <ErrorNotice error={updateError} prefix="Could not update sample" />
      <ErrorNotice error={removeError} prefix="Could not remove sample" />

      {proposedSamples.length > 0 && editable && (
        <div className="stack tight" aria-label="Staged audition candidates">
          <h3 className="small">Audition candidates (not active until kept)</h3>
          {proposedSamples.map((sample) => (
            <SampleRow
              key={sample.id}
              sample={sample}
              editable={editable}
              busy={mutatingSample}
              onKeep={() => onKeep(sample.id)}
              onDiscard={() => onDiscard(sample.id)}
            />
          ))}
        </div>
      )}

      <div className="stack tight">
        <h3 className="small">Kept speech examples ({keptSamples.length})</h3>
        {keptSamples.length === 0 ? (
          <p className="muted small">
            No speech examples yet. Add one below, harvest from scenes, or run an audition.
          </p>
        ) : (
          keptSamples.map((sample) => (
            <SampleRow
              key={sample.id}
              sample={sample}
              editable={editable}
              busy={mutatingSample}
              onTogglePin={() => onTogglePin(sample)}
              onDelete={() => onDelete(sample.id)}
            />
          ))
        )}

        {editable && (
          <form
            className="stack tight"
            onSubmit={(event) => {
              event.preventDefault()
              if (!newLine.trim()) return
              onAdd({
                line: newLine.trim(),
                register_tag: newRegister.trim(),
                partner_entity_id: newPartner || null,
                note: newNote.trim(),
                origin: 'author',
              })
              setNewLine('')
              setNewRegister('')
              setNewPartner('')
              setNewNote('')
            }}
          >
            <Field label="Add a spoken line">
              {(props) => (
                <input
                  {...props}
                  maxLength={1000}
                  value={newLine}
                  placeholder="Save the speech for the magistrate. Give me the key."
                  onChange={(e) => setNewLine(e.target.value)}
                />
              )}
            </Field>
            <div className="grid-2">
              <Field label="Register (optional)">
                {(props) => (
                  <input
                    {...props}
                    list={registerListId}
                    maxLength={80}
                    value={newRegister}
                    placeholder="Under pressure"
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
            <datalist id={registerListId}>
              {commonRegisters.map((r) => (
                <option key={r} value={r}>
                  {formatRegister(r)}
                </option>
              ))}
            </datalist>
            <Field label="Why it works (optional)">
              {(props) => (
                <input
                  {...props}
                  maxLength={400}
                  value={newNote}
                  placeholder="Short imperative; deflects emotion"
                  onChange={(e) => setNewNote(e.target.value)}
                />
              )}
            </Field>
            <ErrorNotice error={addError} prefix="Could not add sample" />
            <div>
              <Button size="sm" type="submit" disabled={!newLine.trim() || addingSample}>
                {addingSample ? 'Adding…' : 'Add sample'}
              </Button>
            </div>
          </form>
        )}
      </div>
    </div>
  )
}

function SampleRow({
  sample,
  editable,
  busy,
  onKeep,
  onDiscard,
  onTogglePin,
  onDelete,
}: {
  sample: VoiceSample
  editable: boolean
  busy: boolean
  onKeep?: () => void
  onDiscard?: () => void
  onTogglePin?: () => void
  onDelete?: () => void
}) {
  return (
    <div className="row spread row-start">
      <div className="stack tight small grow">
        <div>
          <strong>“{sample.line}”</strong>
        </div>
        <div className="actions">
          {sample.register_tag && (
            <Badge tone="neutral">{formatRegister(sample.register_tag)}</Badge>
          )}
          <Badge tone={sample.status === 'proposed' ? 'warn' : 'accent'}>
            {ORIGIN_LABELS[sample.origin] ?? words(sample.origin)}
          </Badge>
          {sample.pinned && <Badge tone="accent">Pinned</Badge>}
          {sample.note && <span className="muted">{sample.note}</span>}
        </div>
      </div>
      {editable && (
        <div className="actions">
          {onKeep && (
            <Button size="sm" variant="primary" disabled={busy} onClick={onKeep}>
              Keep
            </Button>
          )}
          {onDiscard && (
            <Button size="sm" variant="ghost" disabled={busy} onClick={onDiscard}>
              Discard
            </Button>
          )}
          {onTogglePin && (
            <Button size="sm" variant="ghost" disabled={busy} onClick={onTogglePin}>
              {sample.pinned ? 'Unpin' : 'Pin'}
            </Button>
          )}
          {onDelete && (
            <Button size="sm" variant="ghost" disabled={busy} onClick={onDelete}>
              Remove
            </Button>
          )}
        </div>
      )}
    </div>
  )
}
