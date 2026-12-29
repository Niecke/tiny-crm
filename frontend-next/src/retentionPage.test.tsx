import { QueryClientProvider } from '@tanstack/react-query'
import { createMemoryHistory, createRouter, RouterProvider } from '@tanstack/react-router'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { HttpResponse } from 'msw'
import type { ReactNode } from 'react'
import { describe, expect, test, vi } from 'vitest'
import type { RetentionEntry } from './api/types'
import { routeTree } from './routeTree.gen'
import { me } from './test/fixtures'
import { withQueryClient } from './test/query'
import { http, server, testApi } from './test/server'

vi.mock('./components/AppShell', () => ({ AppShell: ({ children }: { children: ReactNode }) => <>{children}</> }))
vi.mock('./theme', async (importOriginal) => ({ ...(await importOriginal<object>()), useAppliedTheme: () => undefined }))
vi.mock('./token', async (importOriginal) => ({ ...(await importOriginal<object>()), getToken: () => 'token' }))
vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener: () => undefined, removeEventListener: () => undefined }))

const entry = (overrides: Partial<RetentionEntry> = {}): RetentionEntry => ({
  id: 'mark-1',
  kind: 'organization',
  record_id: 'org-1',
  name: 'Acme Solar GmbH',
  archived: false,
  last_contact_on: '2024-03-12',
  marked_at: '2026-03-13T03:37:00Z',
  approved_at: null,
  error: null,
  counts: {
    contacts: 2,
    interactions: 3,
    letters: 1,
    documents: 1,
    tasks: 0,
    notes: 0,
    lead_candidates: 0,
    deals: 1,
  },
  paperless_copies: 0,
  ...overrides,
})

function open(items: RetentionEntry[]) {
  const calls: string[] = []
  const pending = items.filter((e) => e.approved_at === null || e.error !== null).length
  server.use(
    http.get('/users/me', ({ response }) => response(200).json(me())),
    http.get('/retention/', ({ response }) => response(200).json({ items, total: items.length, skip: 0, limit: 25 })),
    http.get('/retention/count', ({ response }) => response(200).json({ pending })),
    http.post('/retention/{mark_id}/approve', ({ params, response }) => {
      calls.push(`approve ${params.mark_id}`)
      return response.untyped(HttpResponse.json(null, { status: 202 }))
    }),
    http.post('/retention/approve-all', async ({ request, response }) => {
      calls.push(`approve all ${(await request.json()).expected}`)
      return response(202).json({ approved: pending })
    }),
    http.post('/retention/{mark_id}/keep', ({ params, response }) => {
      calls.push(`keep ${params.mark_id}`)
      return response(204).empty()
    }),
  )
  const { queryClient } = withQueryClient()
  const router = createRouter({
    routeTree,
    history: createMemoryHistory({ initialEntries: ['/retention'] }),
    context: { api: testApi(), config: { apiUrl: 'http://api.test' }, queryClient } as never,
  })
  render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  )
  return calls
}

const slow = { timeout: 5000 }

describe('data retention page', () => {
  test('says when nothing is due', async () => {
    open([])
    expect(await screen.findByText('Nothing is due for deletion.', undefined, slow)).toBeInTheDocument()
  }, 20000)

  test('lists what an approval removes, and deletes one only after asking', async () => {
    const calls = open([entry({ paperless_copies: 1 })])
    const row = (await screen.findByRole('link', { name: 'Acme Solar GmbH' }, slow)).closest('li')!
    expect(row).toHaveTextContent('Deletes 2 contacts, 3 interactions, 1 letter, 1 document. Anonymizes 1 deal.')

    await userEvent.click(within(row).getByRole('button', { name: 'Delete' }))
    const dialog = await screen.findByRole('dialog')
    expect(dialog).toHaveTextContent('cannot be undone')
    expect(dialog).toHaveTextContent('Paperless-ngx')
    expect(calls).toEqual([])

    await userEvent.click(within(dialog).getByRole('button', { name: 'Delete' }))
    await waitFor(() => expect(calls).toEqual(['approve mark-1']))
  }, 20000)

  test('counts the notes an approval removes', async () => {
    open([entry({ counts: { ...entry().counts, notes: 2 } })])
    const row = (await screen.findByRole('link', { name: 'Acme Solar GmbH' }, slow)).closest('li')!
    expect(row).toHaveTextContent('2 notes')
  }, 20000)

  test('deletes all with the number that was shown', async () => {
    const calls = open([entry(), entry({ id: 'mark-2', record_id: 'org-2', name: 'Other' })])
    await userEvent.click(await screen.findByRole('button', { name: 'Delete all (2)' }, slow))
    const dialog = await screen.findByRole('dialog')
    expect(dialog).toHaveTextContent('2 entries')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Delete all' }))
    await waitFor(() => expect(calls).toEqual(['approve all 2']))
  }, 20000)

  test('keeps an entry, but offers no keep for a deal on its own', async () => {
    const calls = open([entry(), entry({ id: 'mark-2', kind: 'deal', record_id: 'deal-1', name: 'Old deal' })])
    const deal = (await screen.findByRole('link', { name: 'Old deal' }, slow)).closest('li')!
    expect(within(deal).queryByRole('button', { name: 'Keep' })).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Keep' }))
    await waitFor(() => expect(calls).toEqual(['keep mark-1']))
  }, 20000)

  test('shows an approved entry as being deleted and a failed one with a retry', async () => {
    const calls = open([
      entry({ approved_at: '2026-12-23T10:00:00Z' }),
      entry({
        id: 'mark-2',
        record_id: 'org-2',
        name: 'Other',
        approved_at: '2026-12-23T10:00:00Z',
        error: 'The stored files could not be erased.',
      }),
    ])
    const running = (await screen.findByRole('link', { name: 'Acme Solar GmbH' }, slow)).closest('li')!
    expect(running).toHaveTextContent('Deleting…')
    expect(within(running).queryByRole('button')).not.toBeInTheDocument()
    const failed = screen.getByRole('link', { name: 'Other' }).closest('li')!
    expect(failed).toHaveTextContent('The stored files could not be erased.')
    await userEvent.click(within(failed).getByRole('button', { name: 'Try again' }))
    await waitFor(() => expect(calls).toEqual(['approve mark-2']))
  }, 20000)
})
