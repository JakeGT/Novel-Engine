import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { expectAccessible, mockApi, renderInProject } from '../test/harness'
import { WorldResearchPage } from './WorldResearchPage'

afterEach(() => vi.unstubAllGlobals())

const SAMPLE_DOSSIER = {
  id: 'wrd_01',
  branch_id: null,
  anchor_query: 'Exeter, Devon',
  era_genre_brief: '1840s gaslamp harbour mystery',
  parallelism_mode: 'fictional_parallel',
  effort: 'quick',
  status: 'draft',
  drill_down_entity_id: null,
  job_id: 'job_01',
  proposal_id: null,
  created_by: 'usr_local',
  created_at: '2026-12-23T10:00:00Z',
  updated_at: '2026-12-23T10:01:00Z',
  content: {
    summary: 'A red-sandstone river port shaped by canal tolls and fog-bound wharves.',
    places: [
      {
        key: 'redwater_quay',
        real_world_name: 'Exeter Quay',
        fictional_name: 'Redwater Quay',
        kind: 'harbor',
        entity_type: 'Location',
        summary: 'Sandstone cellars and brick weigh-houses beside the tidal basin.',
        atmosphere: 'Tar smoke and wet slate.',
        architecture: 'Red sandstone retaining walls.',
        osm_id: 'way/10102',
        wikidata_id: 'Q5420123',
        lat: 50.7181,
        lon: -3.5326,
        norm_x: 0.35,
        norm_y: 0.72,
        reliability_tier: 'gazetteer',
        source_urls: ['https://www.openstreetmap.org/way/10102'],
        adaptation_notes: 'Parallel of Exeter Quay.',
        selected: true,
        canon_entity_id: null,
      },
      {
        key: 'bell_close',
        real_world_name: 'Cathedral Close',
        fictional_name: 'Bell Close',
        kind: 'quarter',
        entity_type: 'Location',
        summary: 'Walled elm square around the twin-towered minster.',
        atmosphere: 'Quiet chimes.',
        architecture: 'Gothic sandstone.',
        osm_id: 'way/10101',
        wikidata_id: null,
        lat: 50.7225,
        lon: -3.5299,
        norm_x: 0.62,
        norm_y: 0.31,
        reliability_tier: 'historical',
        source_urls: ['https://en.wikipedia.org/wiki/Exeter'],
        adaptation_notes: 'Parallel of Cathedral Close.',
        selected: true,
        canon_entity_id: null,
      },
    ],
    factions: [
      {
        key: 'canal_wardens',
        real_world_name: 'Exeter Custom House',
        fictional_name: 'The Canal Wardens',
        kind: 'guild',
        summary: 'Toll collectors controlling every lighter entering the basin.',
        home_place_key: 'redwater_quay',
        wikidata_id: null,
        reliability_tier: 'historical',
        source_urls: [],
        adaptation_notes: '',
        selected: true,
        canon_entity_id: null,
      },
    ],
    events: [
      {
        key: 'lock_charter',
        real_world_name: 'Exeter Ship Canal Opening',
        fictional_name: 'The Deep-Cut Lock Charter',
        era_label: 'Three centuries prior',
        summary: 'Merchants cut a locked ship channel past the weir.',
        place_keys: ['redwater_quay'],
        reliability_tier: 'historical',
        source_urls: [],
        selected: true,
      },
    ],
    distances: [
      {
        from_key: 'redwater_quay',
        to_key: 'bell_close',
        distance_km: 0.53,
        mode: 'walking',
        estimated_minutes: 8,
        story_amount: 0.133,
        story_unit: 'hour',
        reliability_tier: 'gazetteer',
        selected: true,
      },
    ],
    culture_notes: [
      {
        key: 'leat_mist',
        title: 'Mill-leat fog bells',
        category: 'atmosphere',
        content: 'Watchmen ring bronze handbells along the leats at dusk.',
        reliability_tier: 'local_lore',
        source_urls: [],
        selected: true,
      },
    ],
    citations: [
      {
        url: 'https://en.wikipedia.org/wiki/Exeter',
        title: 'Wikipedia: Exeter',
        provider: 'wikipedia',
        reliability_tier: 'historical',
        excerpt: 'Historic cathedral city on the River Exe.',
      },
    ],
    manual_excerpts: [],
    visual_cues: {
      architecture: 'Red sandstone wharves and gothic minster.',
      climate_and_light: 'Amber gaslamp haze.',
      palette_and_materials: 'Sandstone, slate, iron.',
      avoid_cues: 'modern cars, neon signs',
      prompt_seeds: ['Establishing view of Redwater Quay at dusk.'],
    },
    notices: [],
  },
}

function baseMocks(overrides: Record<string, unknown> = {}) {
  return mockApi({
    'GET /research/settings': { enabled: true },
    'GET /world-research/dossiers': { items: [SAMPLE_DOSSIER] },
    'GET /world-research/parallel-map': { items: [] },
    'POST /world-research/dossiers/wrd_01/seed-review': {
      dossier_id: 'wrd_01',
      proposal_id: 'proposal_99',
      via: 'web',
      status: 'needs_review',
      operations_count: 5,
      notes_saved: 1,
      mappings_saved: 3,
      travel_times_applied: 0,
      suggested_travel_times: [],
    },
    'POST /world-research/dossiers/wrd_01/seed-visuals': {
      dossier_id: 'wrd_01',
      theme_id: 'painterly',
      base_checkpoint: 'flux-dev',
      negative_guidance: 'modern cars, neon signs',
      prompt_seeds: ['Establishing view of Redwater Quay at dusk.'],
    },
    ...overrides,
  })
}

describe('WorldResearchPage', () => {
  it('renders accessible SVG map, blocks unsafe citation URLs, enforces save-before-seed, and passes a11y checks', async () => {
    const withUnsafeCitation = {
      ...SAMPLE_DOSSIER,
      content: {
        ...SAMPLE_DOSSIER.content,
        citations: [
          ...SAMPLE_DOSSIER.content.citations,
          {
            url: 'javascript:alert(1)',
            title: 'Bad scheme link',
            provider: 'untrusted',
            reliability_tier: 'local_lore',
            excerpt: '',
          },
        ],
      },
    }
    baseMocks({ 'GET /world-research/dossiers': { items: [withUnsafeCitation] } })
    const user = userEvent.setup()
    const { container } = renderInProject(<WorldResearchPage />)

    expect(await screen.findByRole('heading', { name: 'World research' })).toBeInTheDocument()
    expect(
      await screen.findByRole('group', { name: /Schematic district and route map for Exeter, Devon/i }),
    ).toBeInTheDocument()

    // Keyboard activation of a map marker updates the inspected summary
    const bellNode = screen.getByRole('button', { name: 'Inspect Bell Close' })
    bellNode.focus()
    await user.keyboard('{Enter}')
    expect(bellNode).toHaveAttribute('aria-pressed', 'true')

    // Unsafe citation scheme renders as plain text, not an anchor tag
    expect(screen.getByText('Bad scheme link').closest('a')).toBeNull()
    const wikiLink = screen.getByRole('link', { name: 'Wikipedia: Exeter' })
    expect(wikiLink).toHaveAttribute('rel', 'noopener noreferrer')

    // Dirty edits disable Send to Review until saved
    const storyNameInput = screen.getByDisplayValue('Redwater Quay')
    await user.type(storyNameInput, ' Basin')
    expect(screen.getByRole('button', { name: 'Send to Review' })).toBeDisabled()
    await user.clear(storyNameInput)
    await user.type(storyNameInput, 'Redwater Quay')
    // Save dossier edits clears dirty flag and unlocks Send to Review
    baseMocks({
      'GET /world-research/dossiers': { items: [withUnsafeCitation] },
      'PATCH /world-research/dossiers/wrd_01': withUnsafeCitation,
    })
    await user.click(screen.getByRole('button', { name: 'Save dossier edits' }))
    expect(await screen.findByRole('button', { name: 'Send to Review' })).toBeEnabled()

    // Seed to Review
    await user.click(screen.getByRole('button', { name: 'Send to Review' }))
    expect(await screen.findByText(/Sent to your review queue/i)).toBeInTheDocument()

    // Seed visual cues
    await user.click(screen.getByRole('button', { name: 'Seed visual cues' }))
    expect(await screen.findByText(/Visual cues applied/i)).toBeInTheDocument()

    await waitFor(async () => {
      await expectAccessible(container)
    })
  })

  it('hides world builder controls for read-only viewers', async () => {
    baseMocks()
    renderInProject(<WorldResearchPage />, { context: { canWrite: false } })

    expect(await screen.findByRole('heading', { name: 'World research' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Start research' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Send to Review' })).not.toBeInTheDocument()
  })
})
