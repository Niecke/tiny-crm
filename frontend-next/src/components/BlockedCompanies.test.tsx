import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { HttpResponse } from 'msw'
import { describe, expect, test } from 'vitest'
import type { LeadBlockRead } from '../api/types'
import { http, server, testApi } from '../test/server'
import { withQueryClient } from '../test/query'
import { BlockedCompanies } from './BlockedCompanies'

const block = (over: Partial<LeadBlockRead> = {}): LeadBlockRead => ({
  id: 'b1',
  name_key: 'foo',
  company_name: 'Foo GmbH',
  reason: 'objection',
  blocked_at: '2026-01-02T00:00:00Z',
  expires_on: '2029-01-02',
  note: 'Letter of 1 Jan',
  created_at: '2026-01-02T00:00:00Z',
  ...over,
})

function show(items: LeadBlockRead[]) {
  server.use(
    http.get('/leads/blocks', ({ response }) => response(200).json({ items, total: items.length, skip: 0, limit: 25 })),
  )
  const { wrapper } = withQueryClient()
  return render(<BlockedCompanies api={testApi()} page={1} onPageChange={() => {}} />, { wrapper })
}

describe('BlockedCompanies', () => {
  test('lists blocks with the day they are kept until', async () => {
    show([block()])

    expect(await screen.findByText('Foo GmbH')).toBeInTheDocument()
    expect(screen.getByText(/Objection · Blocked/)).toBeInTheDocument()
    expect(screen.getByText(/Kept until/)).toBeInTheDocument()
    expect(screen.getByText(/Letter of 1 Jan/)).toBeInTheDocument()
  })

  test('says so when nothing is blocked', async () => {
    show([])

    expect(await screen.findByText('No blocked companies.')).toBeInTheDocument()
  })

  test('blocks only after the confirmation that says the lead data is deleted', async () => {
    const bodies: unknown[] = []
    server.use(
      http.post('/leads/blocks', async ({ request, response }) => {
        bodies.push(await request.json())
        return response(201).json(block({ company_name: 'New Co' }))
      }),
    )
    show([])
    await screen.findByText('No blocked companies.')

    await userEvent.type(screen.getByLabelText('Company'), '  New Co ')
    await userEvent.click(screen.getByRole('button', { name: 'Block company' }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText(/deleted for good/)).toBeInTheDocument()
    expect(bodies).toEqual([])

    await userEvent.click(within(dialog).getByRole('button', { name: 'Block and delete' }))

    await waitFor(() => expect(bodies).toHaveLength(1))
    expect(bodies[0]).toMatchObject({ company_name: 'New Co', reason: 'objection', note: null })
  })

  test('shows the API error in the dialog', async () => {
    server.use(
      http.post('/leads/blocks', ({ response }) =>
        response.untyped(HttpResponse.json({ detail: 'This company has objected' }, { status: 409 })),
      ),
    )
    show([])
    await screen.findByText('No blocked companies.')

    await userEvent.type(screen.getByLabelText('Company'), 'Foo')
    await userEvent.click(screen.getByRole('button', { name: 'Block company' }))
    await userEvent.click(await screen.findByRole('button', { name: 'Block and delete' }))

    expect(await screen.findByText(/This company has objected/)).toBeInTheDocument()
  })

  test('removes a block only after confirming', async () => {
    const removed: string[] = []
    server.use(
      http.delete('/leads/blocks/{block_id}', ({ params, response }) => {
        removed.push(String(params.block_id))
        return response(204).empty()
      }),
    )
    show([block()])

    await userEvent.click(await screen.findByRole('button', { name: 'Remove Foo GmbH' }))
    expect(removed).toEqual([])
    const dialog = await screen.findByRole('dialog')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Remove' }))

    await waitFor(() => expect(removed).toEqual(['b1']))
  })
})
