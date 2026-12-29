import type { SpeechRules } from '../../api/client'
import { Button, ErrorNotice, Field } from '../ui'

interface Props {
  rules: SpeechRules
  editable: boolean
  loading: boolean
  dirty: boolean
  saving: boolean
  savedNotice: string | null
  error: unknown
  onChangeField: (field: keyof SpeechRules, value: string) => void
  onSave: () => void
}

export function SpeechRulesForm({
  rules,
  editable,
  loading,
  dirty,
  saving,
  savedNotice,
  error,
  onChangeField,
  onSave,
}: Props) {
  const locked = !editable || loading || saving

  return (
    <div className="stack tight">
      <div className="grid-2">
        <Field label="Cadence &amp; rhythm">
          {(props) => (
            <input
              {...props}
              maxLength={400}
              value={rules.cadence ?? ''}
              readOnly={locked}
              placeholder="Clipped sentences; interrupts when cornered"
              onChange={(e) => onChangeField('cadence', e.target.value)}
            />
          )}
        </Field>
        <Field label="Vocabulary &amp; diction">
          {(props) => (
            <input
              {...props}
              maxLength={400}
              value={rules.vocabulary ?? ''}
              readOnly={locked}
              placeholder="Dockyard slang, nautical precision"
              onChange={(e) => onChangeField('vocabulary', e.target.value)}
            />
          )}
        </Field>
        <Field label="Contractions">
          {(props) => (
            <input
              {...props}
              maxLength={400}
              value={rules.contractions ?? ''}
              readOnly={locked}
              placeholder="Heavy contractions except with magistrates"
              onChange={(e) => onChangeField('contractions', e.target.value)}
            />
          )}
        </Field>
        <Field label="Verbal tics">
          {(props) => (
            <input
              {...props}
              maxLength={400}
              value={rules.verbal_tics ?? ''}
              readOnly={locked}
              placeholder="Calls rivals 'friend'; repeats numbers"
              onChange={(e) => onChangeField('verbal_tics', e.target.value)}
            />
          )}
        </Field>
      </div>
      <Field label="Never does in speech">
        {(props) => (
          <input
            {...props}
            maxLength={400}
            value={rules.never_does ?? ''}
            readOnly={locked}
            placeholder="Never apologizes first; never uses flowery metaphors"
            onChange={(e) => onChangeField('never_does', e.target.value)}
          />
        )}
      </Field>
      <Field label="Additional voice notes">
        {(props) => (
          <textarea
            {...props}
            rows={2}
            maxLength={1000}
            value={rules.notes ?? ''}
            readOnly={locked}
            placeholder="Any subtext, silence habits, or register shifts"
            onChange={(e) => onChangeField('notes', e.target.value)}
          />
        )}
      </Field>
      {editable && (
        <div className="actions">
          <Button
            size="sm"
            variant="primary"
            disabled={!dirty || loading || saving}
            onClick={onSave}
          >
            {saving ? 'Saving…' : 'Save voice rules'}
          </Button>
          {savedNotice && (
            <span className="hint" role="status">
              {savedNotice}
            </span>
          )}
          <ErrorNotice error={error} prefix="Could not save voice rules" />
        </div>
      )}
    </div>
  )
}
