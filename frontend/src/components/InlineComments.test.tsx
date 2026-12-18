import { screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import { InlineComments } from './InlineComments'
import { expectAccessible, expectPlainLanguage, mockApi, renderInProject } from '../test/harness'

describe('InlineComments', () => {
  it('displays threads with a diff card and applies an edit on click', async () => {
    const user = userEvent.setup()
    const apiMock = mockApi({
      'GET /comments': {
        items: [
          {
            comment: {
              id: 'cmt_1',
              target_kind: 'scene',
              target_id: 'sc1',
              target_field: '',
              branch_id: null,
              anchor: { version_id: 'v1', start: 0, end: 19, quote: 'The lamps were out.', prefix: '', suffix: '' },
              author_kind: 'author',
              body: 'Make it colder.',
              status: 'open',
              source_finding_id: null,
              created_at: new Date().toISOString(),
              updated_at: new Date().toISOString(),
            },
            replies: [
              {
                id: 'rpl_1',
                comment_id: 'cmt_1',
                author_kind: 'assistant',
                body: 'Suggested a frostier line.',
                agent_run_id: 'run_1',
                proposal_id: null,
                created_at: new Date().toISOString(),
              },
            ],
            patches: [
              {
                id: 'pch_1',
                comment_id: 'cmt_1',
                target_kind: 'scene',
                target_id: 'sc1',
                target_field: '',
                anchor: { version_id: 'v1', start: 0, end: 19, quote: 'The lamps were out.', prefix: '', suffix: '' },
                replacement: 'Frost glazed the dead lamps.',
                reason: 'Sharper weather cue',
                status: 'proposed',
                applied_version_id: null,
                agent_run_id: 'run_1',
                created_at: new Date().toISOString(),
                decided_at: null,
              },
            ],
            located_start: 0,
            located_end: 19,
            orphaned: false,
            read_only_finding: false,
          },
        ],
      },
      'POST /comments/patches/pch_1/accept': {
        id: 'pch_1',
        comment_id: 'cmt_1',
        target_kind: 'scene',
        target_id: 'sc1',
        target_field: '',
        anchor: { version_id: 'v1', start: 0, end: 19, quote: 'The lamps were out.', prefix: '', suffix: '' },
        replacement: 'Frost glazed the dead lamps.',
        reason: 'Sharper weather cue',
        status: 'accepted',
        applied_version_id: 'v2',
        agent_run_id: 'run_1',
        created_at: new Date().toISOString(),
        decided_at: new Date().toISOString(),
      },
    })
    const { container } = renderInProject(<InlineComments targetKind="scene" targetId="sc1" />, {
      path: 'plan/sc1/studio',
      at: 'plan/sc1/studio',
    })

    expect(await screen.findByText('Make it colder.')).toBeInTheDocument()
    expect(screen.getByText('Frost glazed the dead lamps.')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Accept edit' }))
    expect(apiMock.find('POST', '/comments/patches/pch_1/accept')).toHaveLength(1)
    expectPlainLanguage(container)
    await expectAccessible(container)
  })
})
