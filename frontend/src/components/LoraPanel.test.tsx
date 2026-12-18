import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import {
  expectAccessible,
  expectPlainLanguage,
  mockApi,
  renderInProject,
  type RecordedCall,
} from '../test/harness'
import { LoraPanel } from './LoraPanel'

describe('LoraPanel', () => {
  it('supports Gate 1 locking and Gate 2 activation with story-time window', async () => {
    const user = userEvent.setup()
    let activatedBody: unknown = null
    let locked = false
    mockApi({
      'GET /lora-datasets': () => ({
        items: [
          {
            id: 'lds_1',
            entity_id: 'e1',
            scope_kind: 'character',
            trigger_word: 'ne_aria_01',
            items: [{ asset_id: 'ast_1', version_id: 'ver_1', caption: 'ne_aria_01, cloak' }],
            bundle_sha256: locked ? 'abc' : null,
            locked_at: locked ? '2026-12-18T00:00:00Z' : null,
            created_at: '2026-12-18T00:00:00Z',
          },
        ],
      }),
      'GET /loras': () => ({
        items: [
          {
            id: 'lra_1',
            dataset_id: 'lds_1',
            entity_id: 'e1',
            scope_kind: 'character',
            name: 'Scarred Aria',
            trigger_word: 'ne_aria_01',
            theme_id: 'anime-manga',
            base_checkpoint: 'illustrious-xl-v1',
            status: 'awaiting_review',
            branch_id: null,
            applies_from: null,
            applies_until: null,
            weights_sha256: 'deadbeef',
            weights_bytes: 128,
            has_validation_grid: false,
            recipe: {},
            default_strength: 0.85,
            created_at: '2026-12-18T00:00:00Z',
            activated_at: null,
          },
        ],
      }),
      'POST /lora-datasets/lds_1/lock': () => {
        locked = true
        return {
          id: 'lds_1',
          entity_id: 'e1',
          scope_kind: 'character',
          trigger_word: 'ne_aria_01',
          items: [{ asset_id: 'ast_1', version_id: 'ver_1', caption: 'ne_aria_01, cloak' }],
          bundle_sha256: 'abc',
          locked_at: '2026-12-18T00:00:00Z',
          created_at: '2026-12-18T00:00:00Z',
        }
      },
      'POST /loras/lra_1/activate': (call: RecordedCall) => {
        activatedBody = call.body
        return {
          id: 'lra_1',
          dataset_id: 'lds_1',
          entity_id: 'e1',
          scope_kind: 'character',
          name: 'Scarred Aria',
          trigger_word: 'ne_aria_01',
          theme_id: 'anime-manga',
          base_checkpoint: 'illustrious-xl-v1',
          status: 'active',
          branch_id: null,
          applies_from: 10,
          applies_until: null,
          weights_sha256: 'deadbeef',
          weights_bytes: 128,
          has_validation_grid: false,
          recipe: {},
          default_strength: 0.85,
          created_at: '2026-12-18T00:00:00Z',
          activated_at: '2026-12-18T00:01:00Z',
        }
      },
    })

    const { container } = renderInProject(<LoraPanel entityId="e1" subjectName="Aria" />, {
      path: 'entries/e1',
      at: 'entries/e1',
    })
    expect(await screen.findByText('ne_aria_01')).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Lock dataset' }))
    expect(await screen.findByRole('button', { name: 'Train LoRA' })).toBeInTheDocument()

    await user.type(screen.getByLabelText(/Active from story time/i), '10')
    await user.click(screen.getByRole('button', { name: 'Activate' }))
    await waitFor(() => expect(activatedBody).toEqual({ applies_from: 10, applies_until: null }))
    expectPlainLanguage(container)
    await expectAccessible(container)
  })
})
