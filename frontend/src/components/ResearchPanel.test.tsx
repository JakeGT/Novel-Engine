import { screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import { ResearchPanel } from './ResearchPanel'
import { expectAccessible, expectPlainLanguage, mockApi, renderInProject, type RecordedCall } from '../test/harness'

describe('ResearchPanel', () => {
  it('stays opt-in by default, searches once enabled, and saves a cited note', async () => {
    const user = userEvent.setup()
    let enabled = false
    const notes: unknown[] = []
    mockApi({
      'GET /research/settings': () => ({ enabled }),
      'PUT /research/settings': (call: RecordedCall) => {
        enabled = Boolean((call.body as { enabled: boolean }).enabled)
        return { enabled }
      },
      'GET /research/notes': () => ({ items: notes }),
      'POST /research/search': {
        query: 'brass lanterns',
        hits: [
          {
            title: 'Harbour lamps',
            url: 'https://example.org/lamps',
            snippet: 'Oil-burning brass lamps.',
            provider: 'brave',
          },
        ],
      },
      'POST /research/notes': (call: RecordedCall) => {
        const created = {
          id: 'rsn_1',
          ...(call.body as Record<string, unknown>),
          created_at: new Date().toISOString(),
        }
        notes.push(created)
        return created
      },
    })

    const { container } = renderInProject(<ResearchPanel targetKind="entity" targetId="e1" />, {
      path: 'entries/e1',
      at: 'entries/e1',
    })

    expect(await screen.findByText(/Only the short question you type is sent/i)).toBeInTheDocument()
    const checkbox = screen.getByRole('checkbox', { name: /Allow web research/i })
    expect(checkbox).not.toBeChecked()
    await user.click(checkbox)

    const input = await screen.findByLabelText('Research question')
    await user.type(input, 'brass lanterns')
    await user.click(screen.getByRole('button', { name: 'Search' }))
    expect(await screen.findByText('Harbour lamps')).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Save note' }))
    expect(await screen.findByText('Remove')).toBeInTheDocument()
    expectPlainLanguage(container)
    await expectAccessible(container)
  })
})
