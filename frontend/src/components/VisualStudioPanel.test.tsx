import { screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import { VisualStudioPanel } from './VisualStudioPanel'
import { expectAccessible, expectPlainLanguage, mockApi, renderInProject } from '../test/harness'

describe('VisualStudioPanel', () => {
  it('previews context with secret exclusion and queues a draft', async () => {
    const user = userEvent.setup()
    mockApi({
      'GET /visual-style': { theme_id: 'anime-manga', base_checkpoint: 'illustrious-xl-v1', seed_policy: 'random', negative_guidance: '' },
      'GET /visual-drafts': { items: [] },
      'POST /visual-context/preview': {
        target_kind: 'entity',
        target_id: 'e1',
        theme_id: 'anime-manga',
        base_checkpoint: 'illustrious-xl-v1',
        prompt: 'Aria (Character), hair dark',
        negative_prompt: '',
        facts_used: ['hair: dark'],
        secrets_excluded: 1,
        secrets_included: false,
        reference_asset_ids: [],
        loras_used: [],
        composition_slots: [],
      },
      'POST /visual-drafts': {
        job_id: 'job_vis_1',
        manifest: {
          target_kind: 'entity',
          target_id: 'e1',
          theme_id: 'anime-manga',
          base_checkpoint: 'illustrious-xl-v1',
          prompt: 'Aria (Character)',
          negative_prompt: '',
          facts_used: [],
          secrets_excluded: 1,
          secrets_included: false,
          reference_asset_ids: [],
          loras_used: [],
          composition_slots: [],
        },
      },
    })

    const { container } = renderInProject(<VisualStudioPanel targetKind="entity" targetId="e1" />, {
      path: 'entries/e1',
      at: 'entries/e1',
    })

    await user.click(await screen.findByRole('button', { name: 'Preview what will be used' }))
    expect(await screen.findByText(/1 secret fact\(s\) kept out/i)).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Generate draft' }))
    expectPlainLanguage(container)
    await expectAccessible(container)
  })
})
