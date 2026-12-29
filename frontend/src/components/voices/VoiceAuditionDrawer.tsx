import { useState } from 'react'
import type { CanonEntity } from '../../api/client'
import { Button, ErrorNotice, Field } from '../ui'
import { formatRegister } from './registerLabel'

interface Props {
  entityName: string
  otherCharacters: CanonEntity[]
  commonRegisters: string[]
  pending: boolean
  error: unknown
  onRun: (input: {
    registers: string[]
    situation: string
    partner_entity_id: string | null
  }) => void
}

export function VoiceAuditionDrawer({
  entityName,
  otherCharacters,
  commonRegisters,
  pending,
  error,
  onRun,
}: Props) {
  const [situation, setSituation] = useState('')
  const [partner, setPartner] = useState('')
  const [registers, setRegisters] = useState<string[]>(['casual', 'under_pressure'])

  const canRun = Boolean(partner) || registers.length > 0

  return (
    <div className="card quiet stack tight" aria-label="Audition character voice">
      <h3 className="small">Audition {entityName}’s voice</h3>
      <p className="hint">
        Generate candidate spoken lines (solo or 2-character banter). Candidates stay staged until
        you keep them.
      </p>
      <Field label="Scene partner (optional — enables 2-character banter)">
        {(props) => (
          <select {...props} value={partner} onChange={(e) => setPartner(e.target.value)}>
            <option value="">Solo audition</option>
            {otherCharacters.map((c) => (
              <option key={c.id} value={c.id}>
                {c.name}
              </option>
            ))}
          </select>
        )}
      </Field>
      {!partner && (
        <fieldset>
          <legend className="small">Registers</legend>
          <div className="actions">
            {commonRegisters.slice(0, 6).map((reg) => {
              const selected = registers.includes(reg)
              return (
                <button
                  key={reg}
                  type="button"
                  className="chip"
                  aria-pressed={selected}
                  onClick={() =>
                    setRegisters((prev) =>
                      selected ? prev.filter((item) => item !== reg) : [...prev, reg],
                    )
                  }
                >
                  {formatRegister(reg)}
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
            maxLength={400}
            value={situation}
            placeholder="Caught checking the customs ledger at midnight"
            onChange={(e) => setSituation(e.target.value)}
          />
        )}
      </Field>
      <ErrorNotice error={error} prefix="Audition failed" />
      <div className="actions">
        <Button
          size="sm"
          variant="primary"
          icon="spark"
          disabled={pending || !canRun}
          onClick={() => {
            onRun({
              registers: partner ? ['banter'] : registers,
              situation: situation.trim(),
              partner_entity_id: partner || null,
            })
            setSituation('')
          }}
        >
          {pending ? 'Auditioning…' : 'Generate candidate lines'}
        </Button>
      </div>
    </div>
  )
}
