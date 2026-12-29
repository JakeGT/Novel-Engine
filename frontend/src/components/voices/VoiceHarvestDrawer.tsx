import type { HarvestedLine } from '../../api/client'
import { Button, ErrorNotice } from '../ui'

interface Props {
  entityName: string
  items: HarvestedLine[] | undefined
  loading: boolean
  saving: boolean
  error: unknown
  saveError: unknown
  onSaveHarvested: (item: HarvestedLine) => void
}

export function VoiceHarvestDrawer({
  entityName,
  items,
  loading,
  saving,
  error,
  saveError,
  onSaveHarvested,
}: Props) {
  return (
    <div className="card quiet stack tight" aria-label="Harvest dialogue from scenes">
      <h3 className="small">Dialogue spoken by {entityName} in your scenes (free)</h3>
      {loading && <p className="muted small">Scanning scenes…</p>}
      <ErrorNotice error={error} prefix="Could not scan scenes" />
      <ErrorNotice error={saveError} prefix="Could not save harvested sample" />
      {items && items.length === 0 && (
        <p className="muted small">No clearly attributed lines found yet in saved scenes.</p>
      )}
      {items?.map((item, idx) => (
        <div key={`${item.plan_id}-${idx}`} className="row spread">
          <div className="small grow">
            <strong>“{item.line}”</strong>{' '}
            <span className="muted">({item.scene_title})</span>
          </div>
          <Button
            size="sm"
            variant="ghost"
            disabled={item.already_saved || saving}
            onClick={() => onSaveHarvested(item)}
          >
            {item.already_saved ? 'Saved' : 'Save sample'}
          </Button>
        </div>
      ))}
    </div>
  )
}
