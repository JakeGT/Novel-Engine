import { screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import { AgentTrace } from './AgentTrace'
import { expectAccessible, expectPlainLanguage, mockApi, renderInProject } from '../test/harness'

describe('AgentTrace', () => {
  it('shows plain-language run summary and loads steps on demand', async () => {
    const user = userEvent.setup()
    mockApi({
      'GET /agent-runs': {
        items: [
          {
            id: 'run_1',
            mode: 'verify_repair',
            status: 'succeeded',
            branch_id: null,
            target_kind: 'scene',
            target_id: 'sc1',
            job_id: 'job_1',
            rounds_used: 2,
            tool_calls_used: 1,
            prompt_tokens: 120,
            completion_tokens: 90,
            web_touched: true,
            summary: 'Finished with checks passing.',
            error_code: null,
            created_at: new Date().toISOString(),
            finished_at: new Date().toISOString(),
          },
        ],
      },
      'GET /agent-runs/run_1': {
        id: 'run_1',
        mode: 'verify_repair',
        status: 'succeeded',
        branch_id: null,
        target_kind: 'scene',
        target_id: 'sc1',
        job_id: 'job_1',
        rounds_used: 2,
        tool_calls_used: 1,
        prompt_tokens: 120,
        completion_tokens: 90,
        web_touched: true,
        summary: 'Finished with checks passing.',
        error_code: null,
        created_at: new Date().toISOString(),
        finished_at: new Date().toISOString(),
        events: [
          {
            seq: 1,
            kind: 'check',
            name: 'verify',
            outcome: 'ok',
            label: 'Checks passed',
            duration_ms: 42,
            tokens_delta: 0,
            created_at: new Date().toISOString(),
          },
        ],
      },
    })
    const { container } = renderInProject(<AgentTrace jobId="job_1" />, {
      path: 'plan/sc1/studio',
      at: 'plan/sc1/studio',
    })

    expect(await screen.findByText('Finished')).toBeInTheDocument()
    expect(screen.getByText('Used web research')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Show steps' }))
    expect(await screen.findByText('Checks passed')).toBeInTheDocument()
    expectPlainLanguage(container)
    await expectAccessible(container)
  })
})
