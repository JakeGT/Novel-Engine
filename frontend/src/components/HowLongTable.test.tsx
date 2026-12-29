import { screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { entity } from '../test/fixtures'
import { mockApi, problem, renderInProject } from '../test/harness'
import { HowLongTable } from './HowLongTable'

afterEach(() => vi.unstubAllGlobals())

const places = [
  entity({ id: 'loc_1', type: 'Location', name: 'Harbor' }),
  entity({ id: 'loc_2', type: 'Location', name: 'Saltmere' }),
]

describe('HowLongTable', () => {
  it('starts clean with existing rows and enables Save only after an edit', async () => {
    const user = userEvent.setup()
    mockApi({
      'GET /timeline/how-long': {
        version: 2,
        travel: [{ from_id: 'loc_1', to_id: 'loc_2', amount: 3 }],
        lasting: [],
      },
      'GET /entities': { items: places },
    })

    renderInProject(<HowLongTable unit="day" events={[]} spans={[]} />)

    const save = await screen.findByRole('button', { name: 'Save how long things take' })
    expect(save).toBeDisabled()

    const amount = screen.getByLabelText('takes')
    await user.clear(amount)
    await user.type(amount, '5')
    expect(save).toBeEnabled()
  })

  it('surfaces an error notice when loading places fails', async () => {
    mockApi({
      'GET /timeline/how-long': { version: 1, travel: [], lasting: [] },
      'GET /entities': problem(500, 'places_unavailable', 'Places unavailable'),
    })

    renderInProject(<HowLongTable unit="day" events={[]} spans={[]} />)

    expect(await screen.findByText(/Could not load places/)).toBeInTheDocument()
  })
})
