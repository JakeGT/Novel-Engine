import { screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { expectAccessible, mockApi, renderInProject } from '../test/harness'
import { ManuscriptPage } from './ManuscriptPage'

afterEach(() => vi.unstubAllGlobals())

describe('ManuscriptPage', () => {
  it('renders continuous chapters, highlights [TK], shows export pre-flight warning, and passes accessibility', async () => {
    const user = userEvent.setup()
    mockApi({
      'GET /manuscript': {
        title: 'Saltmere Chronicles',
        subtitle: '',
        author_name: '',
        branch_id: null,
        grouping: 'beats_as_chapters',
        scene_break: '* * *',
        total_scenes: 2,
        written_scenes: 2,
        total_words: 420,
        tk_count: 1,
        chapters: [
          {
            number: 1,
            title: 'Harbor Arrival',
            part_title: 'Part One: Fog',
            words: 420,
            scenes: [
              {
                plan_id: 'pln_1',
                scene_number: 1,
                title: 'Lantern Quay',
                arc_title: 'Part One: Fog',
                beat_title: 'Harbor Arrival',
                pov_name: 'Mara Voss',
                source_id: 'src_1',
                version_id: 'ver_1',
                plain_prose: 'Mara stepped onto the quay [TK: check tide].',
                paragraphs: ['Mara stepped onto the quay [TK: check tide].'],
                words: 200,
                tk_markers: [
                  {
                    start: 27,
                    end: 43,
                    line_number: 1,
                    raw: '[TK: check tide]',
                    note: 'check tide',
                    snippet: 'Mara stepped onto the quay [TK: check tide].',
                  },
                ],
              },
            ],
          },
        ],
      },
    })

    const { container } = renderInProject(<ManuscriptPage />, {
      path: 'manuscript',
      at: 'manuscript',
    })
    expect(await screen.findByRole('heading', { level: 1, name: 'Manuscript reader' })).toBeInTheDocument()
    expect(await screen.findByText('Chapter 1: Harbor Arrival')).toBeInTheDocument()
    expect(screen.getByText('[TK: check tide]')).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Export book' }))
    expect(await screen.findByText(/Pre-flight check:/)).toBeInTheDocument()
    expect(screen.getByLabelText('Export format')).toBeInTheDocument()

    await user.type(screen.getByLabelText('Epigraph (optional)'), 'All tides return to stone.')
    expect(
      await screen.findByText('All tides return to stone.', { selector: 'blockquote' }),
    ).toBeInTheDocument()

    await expectAccessible(container)
  })
})
