import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, test } from 'vitest'
import type { ResearchSettingsRead } from '../api/types'
import { withQueryClient } from '../test/query'
import { http, server, testApi } from '../test/server'
import { ResearchSettingsForm } from './ResearchSettingsForm'

const saved: ResearchSettingsRead = {
  configured: true,
  api_base_url: 'https://llm.example.com/v1',
  model_name: 'test-model',
  has_api_key: true,
  search_provider: 'none',
  has_search_api_key: false,
}

const show = (settings: ResearchSettingsRead) => {
  const { wrapper } = withQueryClient()
  render(<ResearchSettingsForm api={testApi()} settings={settings} cancel={null} />, { wrapper })
}

describe('ResearchSettingsForm', () => {
  test('shows a stored key only as "Saved" and keeps it when left empty', async () => {
    const bodies: unknown[] = []
    server.use(
      http.put('/research/settings', async ({ request, response }) => {
        bodies.push(await request.json())
        return response(200).json({ ...saved, model_name: 'other' })
      }),
    )
    show(saved)

    const key = screen.getByLabelText('API key')
    expect(key).toHaveAttribute('type', 'password')
    expect(key).toHaveAttribute('placeholder', 'Saved')
    expect(key).toHaveValue('')

    const model = screen.getByRole('textbox', { name: 'Model' })
    await userEvent.clear(model)
    await userEvent.type(model, 'other')
    // Testing tries the saved settings, so not with unsaved ones on screen.
    expect(screen.getByRole('button', { name: 'Test connection' })).toBeDisabled()
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))

    expect(await screen.findByText('Saved.')).toBeInTheDocument()
    expect(bodies).toEqual([
      {
        api_base_url: 'https://llm.example.com/v1',
        model_name: 'other',
        api_key: null,
        search_provider: 'none',
        search_api_key: null,
      },
    ])
  })

  test('removes only the saved API key on request', async () => {
    const bodies: unknown[] = []
    server.use(
      http.put('/research/settings', async ({ request, response }) => {
        bodies.push(await request.json())
        return response(200).json({ ...saved, has_api_key: false })
      }),
    )
    show(saved)

    await userEvent.click(screen.getByRole('checkbox', { name: 'Remove the saved API key' }))
    expect(screen.queryByLabelText('API key')).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))

    expect(await screen.findByText('Saved.')).toBeInTheDocument()
    expect(bodies).toEqual([expect.objectContaining({ api_key: '', search_api_key: null })])
  })

  test('asks for the search key only with Tavily', async () => {
    show(saved)
    expect(screen.queryByLabelText('Tavily API key')).not.toBeInTheDocument()

    await userEvent.click(screen.getByRole('radio', { name: 'Tavily' }))

    expect(screen.getByLabelText('Tavily API key')).toBeInTheDocument()
  })

  test('reports each provider of a connection test', async () => {
    server.use(
      http.post('/research/settings/test', ({ response }) =>
        response(200).json({ llm: { ok: true }, search: { ok: false, error: 'refused the API key' } }),
      ),
    )
    show({ ...saved, search_provider: 'tavily', has_search_api_key: true })

    await userEvent.click(screen.getByRole('button', { name: 'Test connection' }))

    await waitFor(() => expect(screen.getByText(/refused the API key/)).toBeInTheDocument())
    expect(screen.getByText('Works')).toBeInTheDocument()
    expect(screen.getByText('Failed')).toBeInTheDocument()
  })

  test.each([
    ['TEST_TOO_SOON', 'One test a minute. Try again shortly.'],
    ['Too many requests. Try again in 12 seconds.', 'Too many requests. Try again in 12 seconds.'],
  ])('explains a refused connection test (%s)', async (detail, shown) => {
    server.use(
      http.post('/research/settings/test', ({ response }) =>
        response.untyped(Response.json({ detail }, { status: 429 })),
      ),
    )
    show(saved)

    await userEvent.click(screen.getByRole('button', { name: 'Test connection' }))

    expect(await screen.findByRole('alert')).toHaveTextContent(shown)
  })

  test('cannot save when the server has no key to seal with', () => {
    show({ configured: false, has_api_key: false, search_provider: 'none', has_search_api_key: false })

    expect(screen.getByRole('alert')).toHaveTextContent('RESEARCH_ENCRYPTION_KEY')
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled()
    expect(screen.queryByRole('button', { name: 'Remove' })).not.toBeInTheDocument()
  })
})
