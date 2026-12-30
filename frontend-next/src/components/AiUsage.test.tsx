import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { HttpResponse } from 'msw'
import { describe, expect, test } from 'vitest'
import { meQuery } from '../auth'
import { me } from '../test/fixtures'
import { withQueryClient } from '../test/query'
import { http, server, testApi } from '../test/server'
import { AiUsage, TenantAiUsage } from './AiUsage'

const totals = (requests: number, cost_eur: string | null, unpriced = 0) => ({
  requests,
  failed: 0,
  input_tokens: 1000 * requests,
  output_tokens: 100 * requests,
  cost_eur,
  unpriced,
})

const model = (feature: string, requests: number, cost: string | null, unpriced = 0) => ({
  feature,
  provider: 'anthropic',
  model: 'claude-opus-5-5',
  ...totals(requests, cost, unpriced),
})

const MONTHS = [
  {
    month: '2026-12',
    ...totals(5, '0.012500', 3),
    failed: 1,
    by_model: [model('business_card', 2, '0.012500'), model('research', 3, null, 3)],
  },
  { month: '2026-11', ...totals(1, '1.000000'), by_model: [model('something_new', 1, '1.000000')] },
]

function renderOwn() {
  const api = testApi()
  const { wrapper } = withQueryClient()
  return render(<AiUsage api={api} />, { wrapper })
}

function renderTenant(is_superuser: boolean) {
  const api = testApi()
  const { queryClient, wrapper } = withQueryClient()
  queryClient.setQueryData(meQuery(api).queryKey, me({ is_superuser }))
  return render(<TenantAiUsage api={api} />, { wrapper })
}

const rowOf = (text: string) => screen.getByText(text).closest('tr') as HTMLElement

describe('AiUsage', () => {
  test('shows the newest month, and another once picked', async () => {
    server.use(http.get('/ai-usage', ({ response }) => response(200).json(MONTHS)))
    renderOwn()

    expect(await screen.findByText('5 requests')).toBeInTheDocument()
    expect(screen.getByText('1 failed')).toBeInTheDocument()
    expect(rowOf('Business cards')).toHaveTextContent(/0[.,]0125/)
    // No price is a dash, never zero.
    expect(rowOf('AI research')).toHaveTextContent('—')
    expect(screen.getByText(/3 requests have no cost .*, so the total is incomplete/)).toBeInTheDocument()
    expect(screen.queryByText(/AI_PRICES_EUR/)).toBeNull()
    // Each row says what its own numbers leave out.
    expect(rowOf('AI research')).toHaveTextContent('3 without cost')
    expect(rowOf('Business cards')).not.toHaveTextContent(/failed|without cost/)

    await userEvent.click(screen.getByRole('button', { name: /Month/ }))
    await userEvent.click(screen.getByRole('option', { name: /2026/, selected: false }))

    expect(screen.getByText('1 request')).toBeInTheDocument()
    expect(rowOf('something_new')).toBeInTheDocument()
    expect(screen.queryByText(/have no cost|has no cost/)).toBeNull()
  })

  test('says when there is nothing yet', async () => {
    server.use(http.get('/ai-usage', ({ response }) => response(200).json([])))
    renderOwn()

    expect(await screen.findByText('No AI requests yet.')).toBeInTheDocument()
  })

  test('says when it cannot be loaded', async () => {
    server.use(http.get('/ai-usage', ({ response }) => response.untyped(new HttpResponse(null, { status: 500 }))))
    renderOwn()

    expect(await screen.findByRole('alert')).toHaveTextContent('Could not load')
  })

  test("shows a superuser each user's share", async () => {
    const by_user = [
      { user_id: 'user-1', name: 'Alice', ...totals(4, '0.012500', 3), failed: 1 },
      { user_id: null, name: null, ...totals(1, null) },
    ]
    server.use(
      http.get('/admin/ai-usage', ({ response }) => response(200).json([{ ...MONTHS[0], by_user }])),
    )
    renderTenant(true)

    const table = await screen.findByRole('table', { name: 'By user' })
    expect(within(table).getByText('Alice')).toBeInTheDocument()
    expect(within(table).getByText('System or deleted user')).toBeInTheDocument()
    expect(within(table).getByText('1 failed')).toBeInTheDocument()
    expect(within(table).getByText('3 without cost')).toBeInTheDocument()
    expect(screen.getByText(/Set AI_PRICES_EUR for a model without a price\./)).toBeInTheDocument()
    expect(screen.getByText(/as reported by each user's own AI endpoint/)).toBeInTheDocument()
  })

  test('shows nobody else a section, and asks the API nothing', async () => {
    const requests: string[] = []
    const record = ({ request }: { request: Request }) => requests.push(request.url)
    server.events.on('request:start', record)

    const { container } = renderTenant(false)
    await new Promise((resolve) => setTimeout(resolve, 20))

    expect(container).toBeEmptyDOMElement()
    expect(requests).toEqual([])
    server.events.removeListener('request:start', record)
  })
})
