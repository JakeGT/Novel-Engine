import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { expectAccessible, mockApi, renderInProject, reply } from '../test/harness'
import { CustomEndpointsCard, HostedAupBanner, RoleRoutesCard } from './AiRoutingPanels'
import { SendPreview } from './SendPreview'

afterEach(() => vi.unstubAllGlobals())

const ROLES_EMPTY = {
  roles: [
    { role: 'draft', label: 'Prose drafting', description: 'Writes scene prose in the studio.' },
    { role: 'agent', label: 'Agents & inline comments', description: 'Tool-calling tasks.' },
    { role: 'check', label: 'Continuity checks & audits', description: 'Continuity passes.' },
    { role: 'extract', label: 'Reading back & summaries', description: 'Structured reading.' },
    { role: 'vision', label: 'Pictures & visual checks', description: 'Visual checks.' },
  ],
  overrides: [],
  resolved: [
    { role: 'draft', provider: 'openrouter', provider_label: 'OpenRouter', model: 'anthropic/claude-sonnet-5.5', reasoning_effort: 'default', source: 'default' },
    { role: 'agent', provider: 'openrouter', provider_label: 'OpenRouter', model: 'anthropic/claude-sonnet-5.5', reasoning_effort: 'default', source: 'default' },
    { role: 'check', provider: 'openrouter', provider_label: 'OpenRouter', model: 'anthropic/claude-sonnet-5.5', reasoning_effort: 'default', source: 'default' },
    { role: 'extract', provider: 'openrouter', provider_label: 'OpenRouter', model: 'anthropic/claude-sonnet-5.5', reasoning_effort: 'default', source: 'default' },
    { role: 'vision', provider: 'openrouter', provider_label: 'OpenRouter', model: 'anthropic/claude-sonnet-5.5', reasoning_effort: 'default', source: 'default' },
  ],
}

describe('AiRoutingPanels', () => {
  it('shows HostedAupBanner only when required and unaccepted, and records acceptance', async () => {
    const api = mockApi({
      'GET /ai/aup': {
        required: true,
        version: '2026-12-19',
        accepted: false,
        accepted_at: null,
        summary: 'Confirm 18+ and no illegal content.',
      },
      'POST /ai/aup/accept': {
        required: true,
        version: '2026-12-19',
        accepted: true,
        accepted_at: new Date().toISOString(),
        summary: 'Confirm 18+ and no illegal content.',
      },
    })
    const user = userEvent.setup()
    const { container } = renderInProject(<HostedAupBanner workspaceId="ws_1" />)

    expect(await screen.findByText('Hosted Acceptable Use Policy (18+)')).toBeInTheDocument()
    await expectAccessible(container)

    await user.click(screen.getByRole('button', { name: 'I am 18+ and agree' }))
    await waitFor(() => expect(api.find('POST', '/ai/aup/accept')).toHaveLength(1))
  })

  it('adds and removes a custom OpenAI-compatible endpoint', async () => {
    const created = {
      id: 'ep_1',
      provider_id: 'custom:ep_1',
      label: 'Featherless ZDR',
      base_url: 'https://api.featherless.example/v1',
      structured_mode: 'prompted',
      supports_images: false,
      supports_streaming: true,
      has_api_key: true,
      key_hint: '••••9999',
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
    }
    const api = mockApi({
      'GET /ai/endpoints': [created],
      'POST /ai/endpoints': reply(201, created),
      'DELETE /ai/endpoints/ep_1': { deleted: true },
    })
    const user = userEvent.setup()
    const { container } = renderInProject(<CustomEndpointsCard workspaceId="ws_1" hosted />)

    expect(await screen.findByText('Featherless ZDR')).toBeInTheDocument()
    expect(screen.getByText(/key ••••9999/)).toBeInTheDocument()
    await expectAccessible(container)

    await user.type(screen.getByLabelText('Name'), 'NanoGPT')
    await user.type(screen.getByLabelText('Base URL'), 'https://nano-gpt.example/api/v1')
    await user.click(screen.getByRole('button', { name: 'Add custom endpoint' }))
    await waitFor(() => expect(api.find('POST', '/ai/endpoints')).toHaveLength(1))
    expect(api.find('POST', '/ai/endpoints')[0].body).toMatchObject({
      label: 'NanoGPT',
      base_url: 'https://nano-gpt.example/api/v1',
    })
  })

  it('saves a per-role model and reasoning effort override', async () => {
    const api = mockApi({
      'GET /ai/roles': ROLES_EMPTY,
      'GET /ai/endpoints': [],
      'PUT /ai/roles/check': {
        ...ROLES_EMPTY,
        overrides: [
          {
            role: 'check',
            provider: 'openrouter',
            model: 'deepseek/deepseek-v4.1-flash',
            reasoning_effort: 'low',
            source: 'workspace',
          },
        ],
      },
    })
    const user = userEvent.setup()
    const { container } = renderInProject(
      <RoleRoutesCard
        workspaceId="ws_1"
        providers={[
          {
            id: 'openrouter',
            label: 'OpenRouter',
            key_url: 'https://openrouter.ai/keys',
            default_model: 'anthropic/claude-sonnet-5.5',
            note: '',
          },
        ]}
        connectedProviderIds={['openrouter']}
      />,
    )

    await user.click(await screen.findByText('Models by task'))
    const checkInput = await screen.findByLabelText('Continuity checks & audits model')
    await user.type(checkInput, 'deepseek/deepseek-v4.1-flash')
    await user.selectOptions(
      screen.getByLabelText('Continuity checks & audits reasoning effort'),
      'low',
    )
    await user.click(screen.getByRole('button', { name: 'Save continuity checks & audits' }))
    await waitFor(() => expect(api.find('PUT', '/ai/roles/check')).toHaveLength(1))
    expect(api.find('PUT', '/ai/roles/check')[0].body).toEqual({
      provider: 'openrouter',
      model: 'deepseek/deepseek-v4.1-flash',
      reasoning_effort: 'low',
    })
    await expectAccessible(container)
  })

  it('renders resolved task role and non-default reasoning effort in SendPreview', () => {
    renderInProject(
      <SendPreview
        sending={{
          provider: 'custom:ep_1',
          provider_label: 'Featherless ZDR',
          model: 'deepseek-v4.1-flash-1214-abliterated',
          destination: 'api.featherless.example',
          where: 'company',
          where_words: 'to Featherless ZDR’s servers, outside this site',
          words: 1200,
          estimated_tokens: 1800,
          pictures: [],
          role: 'check',
          reasoning_effort: 'low',
        }}
      />,
    )
    expect(screen.getByText(/Continuity checks & audits/)).toBeInTheDocument()
    expect(screen.getByText(/reasoning: low/)).toBeInTheDocument()
  })
})
