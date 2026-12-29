import { memo, useMemo, type KeyboardEvent } from 'react'
import { Link } from 'react-router-dom'
import type { components } from '../../api/schema'

type Schemas = components['schemas']
type DossierPlace = Schemas['DossierPlace']
type DossierDistance = Schemas['DossierDistance']

const MAP_WIDTH = 640
const MAP_HEIGHT = 340
const PAD_X = 64
const PAD_Y = 42

function projectX(normX: number): number {
  const clamped = Math.max(0, Math.min(1, normX))
  return PAD_X + clamped * (MAP_WIDTH - PAD_X * 2)
}

function projectY(normY: number): number {
  const clamped = Math.max(0, Math.min(1, normY))
  return PAD_Y + clamped * (MAP_HEIGHT - PAD_Y * 2)
}

interface Props {
  anchorQuery: string
  parallelismMode: string
  places: DossierPlace[]
  distances: DossierDistance[]
  selectedMapKey: string | null
  base: string
  onSelectPlace: (key: string) => void
}

export const SchematicDistrictMap = memo(function SchematicDistrictMap({
  anchorQuery,
  parallelismMode,
  places,
  distances,
  selectedMapKey,
  base,
  onSelectPlace,
}: Props) {
  const mappedPlaces = useMemo(
    () => places.filter((p) => p.norm_x != null && p.norm_y != null),
    [places],
  )
  const placeByKey = useMemo(() => new Map(places.map((p) => [p.key, p])), [places])
  const inspectedPlace =
    mappedPlaces.find((p) => p.key === selectedMapKey) ?? mappedPlaces[0] ?? null

  if (mappedPlaces.length === 0) return null

  const labelFor = (place: DossierPlace) =>
    parallelismMode === 'real_world' ? place.real_world_name : place.fictional_name

  const handleNodeKey = (event: KeyboardEvent<SVGGElement>, key: string) => {
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault()
      onSelectPlace(key)
    }
  }

  return (
    <div className="stack tight">
      <h4>Schematic district and route map</h4>
      <p className="muted small">
        Relative layout and travel routes computed from real coordinates
        {parallelismMode === 'fictional_parallel' ? ' (rotated for your fictional parallel).' : '.'}{' '}
        Click or use Tab and Enter on a marker to inspect it.
      </p>
      <div className="world-map-box">
        <svg
          viewBox={`0 0 ${MAP_WIDTH} ${MAP_HEIGHT}`}
          role="group"
          aria-label={`Schematic district and route map for ${anchorQuery}`}
          style={{ width: '100%', height: 'auto', display: 'block', color: 'var(--ink)' }}
        >
          {distances.map((dist, idx) => {
            const fromP = placeByKey.get(dist.from_key)
            const toP = placeByKey.get(dist.to_key)
            if (
              !fromP ||
              !toP ||
              fromP.norm_x == null ||
              fromP.norm_y == null ||
              toP.norm_x == null ||
              toP.norm_y == null
            ) {
              return null
            }
            const x1 = projectX(fromP.norm_x)
            const y1 = projectY(fromP.norm_y)
            const x2 = projectX(toP.norm_x)
            const y2 = projectY(toP.norm_y)
            return (
              <g key={`${dist.from_key}-${dist.to_key}-${idx}`} aria-hidden="true">
                <line
                  x1={x1}
                  y1={y1}
                  x2={x2}
                  y2={y2}
                  stroke="currentColor"
                  strokeOpacity={0.28}
                  strokeWidth={1.5}
                  strokeDasharray="4 4"
                />
                <text
                  x={(x1 + x2) / 2}
                  y={(y1 + y2) / 2 - 4}
                  fontSize="10"
                  textAnchor="middle"
                  fill="currentColor"
                  opacity={0.72}
                >
                  {Math.round(dist.estimated_minutes)}m
                </text>
              </g>
            )
          })}
          {mappedPlaces.map((p) => {
            const cx = projectX(p.norm_x ?? 0.5)
            const cy = projectY(p.norm_y ?? 0.5)
            const isSelected = inspectedPlace?.key === p.key
            const name = labelFor(p)
            return (
              <g
                key={p.key}
                className="world-map-node"
                role="button"
                tabIndex={0}
                aria-pressed={isSelected}
                aria-label={`Inspect ${name}`}
                style={{ cursor: 'pointer' }}
                onClick={() => onSelectPlace(p.key)}
                onKeyDown={(event) => handleNodeKey(event, p.key)}
              >
                <circle
                  className="world-map-halo"
                  cx={cx}
                  cy={cy}
                  r={14}
                  fill="none"
                  stroke="var(--accent)"
                  strokeWidth={isSelected ? 2 : 0}
                  strokeOpacity={isSelected ? 0.9 : 0}
                />
                <circle
                  cx={cx}
                  cy={cy}
                  r={isSelected ? 9 : 6.5}
                  fill={isSelected ? 'var(--accent)' : 'var(--ink)'}
                  opacity={p.selected === false ? 0.35 : 0.92}
                />
                <text
                  x={cx}
                  y={cy + 24}
                  fontSize="12"
                  fontWeight={isSelected ? 700 : 500}
                  textAnchor="middle"
                  fill="currentColor"
                >
                  {name}
                </text>
              </g>
            )
          })}
        </svg>
      </div>
      {inspectedPlace && (
        <div className="small">
          <strong>{labelFor(inspectedPlace)}</strong>{' '}
          {parallelismMode !== 'real_world' && (
            <span className="muted">(parallel of {inspectedPlace.real_world_name})</span>
          )}{' '}
          — {inspectedPlace.summary || inspectedPlace.kind}
          {inspectedPlace.canon_entity_id && (
            <>
              {' · '}
              <Link to={`${base}/entries/${inspectedPlace.canon_entity_id}`}>Open entry</Link>
            </>
          )}
        </div>
      )}
    </div>
  )
})
