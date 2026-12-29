import { render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Scope } from '../api/client'
import { mockApi } from '../test/harness'
import { usePictureUrl } from './pictures'

function ShowPicture({ scope, label }: { scope: Scope; label: string }) {
  const { data } = usePictureUrl(scope, { assetId: 'ast_branch', versionId: 'asv_1' }, 'original')
  return data ? <img alt={label} src={data} /> : null
}

describe('usePictureUrl', () => {
  let revoke: ReturnType<typeof vi.fn>

  beforeEach(() => {
    let n = 0
    revoke = vi.fn()
    vi.stubGlobal(
      'URL',
      Object.assign(URL, {
        createObjectURL: vi.fn(() => `blob:branch-pic-${(n += 1)}`),
        revokeObjectURL: revoke,
      }),
    )
  })

  afterEach(() => vi.unstubAllGlobals())

  it('keeps cached blob URLs isolated per branchId without revoking another branch', async () => {
    mockApi({ 'GET /content': new Blob(['img']) })
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const mainScope: Scope = { workspaceId: 'ws_1', projectId: 'prj_1', branchId: null }
    const whatIfScope: Scope = { workspaceId: 'ws_1', projectId: 'prj_1', branchId: 'br_2' }

    render(
      <QueryClientProvider client={client}>
        <ShowPicture scope={mainScope} label="Main branch" />
        <ShowPicture scope={whatIfScope} label="What-if branch" />
      </QueryClientProvider>,
    )

    const mainImg = await screen.findByRole('img', { name: 'Main branch' })
    const branchImg = await screen.findByRole('img', { name: 'What-if branch' })
    expect(mainImg.getAttribute('src')).toMatch(/^blob:branch-pic-/)
    expect(branchImg.getAttribute('src')).toMatch(/^blob:branch-pic-/)
    expect(mainImg.getAttribute('src')).not.toBe(branchImg.getAttribute('src'))
    await Promise.resolve()
    expect(revoke).not.toHaveBeenCalled()
  })
})
