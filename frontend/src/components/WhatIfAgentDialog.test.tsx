import { screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { WhatIfAgentDialog } from './WhatIfAgentDialog'
import {
  expectAccessible,
  expectPlainLanguage,
  mockApi,
  renderInProject,
  type RecordedCall,
} from '../test/harness'

describe('WhatIfAgentDialog', () => {
  it('validates the goal, submits to /agent-runs/what-if, and reports the forked branch', async () => {
    const user = userEvent.setup()
    const onClose = vi.fn()
    const onStarted = vi.fn()
    let posted: unknown
    mockApi({
      'POST /agent-runs/what-if': (call: RecordedCall) => {
        posted = call.body
        return {
          job_id: 'job_wi_1',
          what_if_id: 'br_wi_1',
          branch_name: 'What if Mara hid the letter?',
          estimated_tokens: 4200,
        }
      },
    })
    const { container } = renderInProject(
      <WhatIfAgentDialog onClose={onClose} onStarted={onStarted} />,
      { path: 'what-ifs', at: 'what-ifs' },
    )

    await user.click(screen.getByRole('button', { name: 'Start exploration' }))
    expect(screen.getByText('Describe what you want the assistant to explore.')).toBeInTheDocument()

    await user.type(screen.getByLabelText('Name for the what-if (optional)'), 'What if Mara hid the letter?')
    await user.type(screen.getByLabelText('What should the assistant explore?'), 'See how the harbour watch reacts.')
    await user.click(screen.getByRole('button', { name: 'Start exploration' }))

    expect(onStarted).toHaveBeenCalledWith({
      job_id: 'job_wi_1',
      what_if_id: 'br_wi_1',
      branch_name: 'What if Mara hid the letter?',
      estimated_tokens: 4200,
    })
    expect(onClose).toHaveBeenCalled()
    expect(posted).toMatchObject({
      title: 'What if Mara hid the letter?',
      goal: 'See how the harbour watch reacts.',
      max_rounds: 6,
    })
    expectPlainLanguage(container)
    await expectAccessible(container)
  })
})
