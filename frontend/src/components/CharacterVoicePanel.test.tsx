import { screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import { BeatSheetPanel } from './BeatSheetPanel'
import { CharacterVoicePanel } from './CharacterVoicePanel'
import { expectAccessible, mockApi, renderInProject, type RecordedCall } from '../test/harness'
import type { CanonEntity } from '../api/client'

const MARA: CanonEntity = {
  id: 'ent_mara',
  type: 'Character',
  name: 'Mara Voss',
  aliases: [],
  attributes: {},
  lifecycle: 'active',
  schema_version_id: 'sch_1',
  created_revision: 1,
  slug: 'mara-voss',
}

describe('CharacterVoicePanel', () => {
  it('edits voice rules, adds samples, harvests dialogue, and stages auditions cleanly', async () => {
    const user = userEvent.setup()
    const samples: Array<Record<string, unknown>> = []
    let savedCadence = ''

    mockApi({
      'GET /entities/ent_mara/voice': () => ({
        entity_id: 'ent_mara',
        entity_name: 'Mara Voss',
        branch_id: null,
        active_profile: savedCadence
          ? {
              id: 'cvp_1',
              entity_id: 'ent_mara',
              speech_rules: {
                cadence: savedCadence,
                vocabulary: '',
                contractions: '',
                verbal_tics: '',
                never_does: '',
                notes: '',
              },
              updated_at: new Date().toISOString(),
            }
          : null,
        profiles: [],
        samples,
        common_registers: ['casual', 'under_pressure', 'lying', 'banter'],
      }),
      'GET /entities': { items: [MARA], total: 1 },
      'PUT /entities/ent_mara/voice': (call: RecordedCall) => {
        const body = call.body as { speech_rules: { cadence: string } }
        savedCadence = body.speech_rules.cadence
        return {
          id: 'cvp_1',
          entity_id: 'ent_mara',
          speech_rules: body.speech_rules,
          updated_at: new Date().toISOString(),
        }
      },
      'POST /entities/ent_mara/voice/samples': (call: RecordedCall) => {
        const created = {
          id: `cvs_${samples.length + 1}`,
          entity_id: 'ent_mara',
          status: 'kept',
          origin: 'author',
          pinned: false,
          created_at: new Date().toISOString(),
          ...(call.body as Record<string, unknown>),
        }
        samples.push(created)
        return created
      },
      'GET /entities/ent_mara/voice/harvest': {
        entity_id: 'ent_mara',
        items: [
          {
            line: 'Put the lantern down.',
            plan_id: 'sc_1',
            scene_title: 'The Quay',
            how: 'tag',
            already_saved: false,
          },
        ],
      },
    })

    const { container } = renderInProject(<CharacterVoicePanel entity={MARA} editable />, {
      path: 'entries/ent_mara',
      at: 'entries/ent_mara',
    })

    const cadenceInput = await screen.findByLabelText(/Cadence/i)
    await user.type(cadenceInput, 'Clipped and dry')
    await user.click(screen.getByRole('button', { name: 'Save voice rules' }))
    expect(await screen.findByText('Voice rules saved.')).toBeInTheDocument()

    await user.type(screen.getByLabelText('Add a spoken line'), 'Save the speech for the magistrate.')
    await user.click(screen.getByRole('button', { name: 'Add sample' }))
    expect(await screen.findByText(/Save the speech for the magistrate/)).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Harvest from my scenes' }))
    expect(await screen.findByText(/Put the lantern down/)).toBeInTheDocument()

    await expectAccessible(container)
  })
})

describe('BeatSheetPanel', () => {
  it('generates, edits, and saves a scene beat sheet accessibly', async () => {
    const user = userEvent.setup()
    let sheet: Record<string, unknown> | null = null

    mockApi({
      'GET /plan/sc_1/studio/beat-sheet': () => sheet,
      'POST /plan/sc_1/studio/beat-sheet/generate': () => {
        sheet = {
          id: 'sbs_1',
          plan_id: 'sc_1',
          branch_id: null,
          opening_bridge: 'Continue in the rain.',
          beats: [
            { id: 'beat_1', text: 'Mara checks the lock.', speaker_registers: {}, status: 'planned' },
          ],
          show_details: [],
          keep_silent: [],
          updated_at: new Date().toISOString(),
        }
        return { sheet, model: 'test-model', prompt_tokens: 100, completion_tokens: 50 }
      },
      'PUT /plan/sc_1/studio/beat-sheet': (call: RecordedCall) => {
        sheet = {
          id: 'sbs_1',
          plan_id: 'sc_1',
          branch_id: null,
          ...(call.body as Record<string, unknown>),
          updated_at: new Date().toISOString(),
        }
        return sheet
      },
    })

    const { container } = renderInProject(
      <BeatSheetPanel planId="sc_1" canWrite words={800} direction="" />,
      { path: 'scenes/sc_1', at: 'scenes/sc_1' },
    )

    await user.click(await screen.findByRole('button', { name: 'Generate beat sheet' }))
    const beatInput = await screen.findByLabelText('Beat 1')
    expect(beatInput).toHaveValue('Mara checks the lock.')

    await user.type(beatInput, ' Then signals Tobin.')
    await user.click(screen.getByRole('button', { name: 'Save beat sheet' }))
    expect(await screen.findByText('Beat sheet saved.')).toBeInTheDocument()

    await expectAccessible(container)
  })
})
