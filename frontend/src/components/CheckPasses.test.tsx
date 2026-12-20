import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import type { PassEstimate } from '../api/client'
import { PassChoices } from './CheckPasses'

const estimate = (check: PassEstimate['check_pass'], total: number): PassEstimate =>
  ({ check_pass: check, label: check, description: '', prompt_tokens: total, completion_tokens: 0, total_tokens: total }) as PassEstimate

const text = (['viewpoint', 'continuity', 'plan', 'voice', 'clarity'] as const).map((item) => estimate(item, 1000))

describe('PassChoices and pictures', () => {
  it('offers the pictures check only for a scene with pictures it can use', async () => {
    const { rerender } = render(<PassChoices passes={[...text, estimate('pictures', 0)]} chosen={[]} onChange={vi.fn()} />)
    expect(screen.queryByRole('checkbox', { name: /pictures/ })).not.toBeInTheDocument()

    const onChange = vi.fn()
    rerender(<PassChoices passes={[...text, estimate('pictures', 2400)]} chosen={['clarity']} onChange={onChange} />)
    const pictures = screen.getByRole('checkbox', { name: /pictures.*about 2,400 tokens/ })
    expect(pictures).not.toBeChecked()
    await userEvent.setup().click(pictures)
    expect(onChange).toHaveBeenCalledWith(['clarity', 'pictures'])
  })
})

describe('PassChoices and the optional passes', () => {
  it('lists the optional passes apart, with their cost, off until ticked', async () => {
    const more = (['motivation', 'physical', 'world', 'repetition'] as const).map((item) => estimate(item, 1500))
    const onChange = vi.fn()
    render(<PassChoices passes={[...text, ...more]} chosen={['viewpoint', 'plan']} onChange={onChange} />)
    const group = screen.getByRole('list', { name: /More you can add/ })
    const boxes = within(group).getAllByRole('checkbox')
    expect(boxes).toHaveLength(4)
    for (const box of boxes) expect(box).not.toBeChecked()
    expect(within(group).getByRole('checkbox', { name: /physical.*about 1,500 tokens/ })).toBeInTheDocument()
    expect(within(group).getByRole('checkbox', { name: /repetition.*about 1,500 tokens/ })).toBeInTheDocument()
    await userEvent.setup().click(within(group).getByRole('checkbox', { name: /world/ }))
    // In the order the passes run, whatever order they were ticked in.
    expect(onChange).toHaveBeenCalledWith(['viewpoint', 'world', 'plan'])
  })
})
