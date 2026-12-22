import { QueryClientProvider } from '@tanstack/react-query'
import { createMemoryHistory, createRouter, RouterProvider } from '@tanstack/react-router'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { ReactNode } from 'react'
import { describe, expect, test, vi } from 'vitest'
import { routeTree } from './routeTree.gen'
import { contact, keepInTouchRow, me } from './test/fixtures'
import { withQueryClient } from './test/query'
import { http, server, testApi } from './test/server'

vi.mock('./components/AppShell', () => ({ AppShell: ({ children }: { children: ReactNode }) => <>{children}</> }))
vi.mock('./theme', async (importOriginal) => ({ ...(await importOriginal<object>()), useAppliedTheme: () => undefined }))
vi.mock('./token', async (importOriginal) => ({ ...(await importOriginal<object>()), getToken: () => 'token' }))

function open(rows: ReturnType<typeof keepInTouchRow>[]) {
  const calls: string[] = []
  server.use(
    http.get('/users/me', ({ response }) => response(200).json(me())),
    http.get('/keep-in-touch/', ({ response }) => response(200).json({ items: rows, total: rows.length, skip: 0, limit: 25 })),
    http.post('/keep-in-touch/{contact_id}/snooze', ({ params, response }) => {
      calls.push(`snooze ${params.contact_id}`)
      return response(200).json(contact({ id: params.contact_id as string }))
    }),
    http.post('/keep-in-touch/{contact_id}/stop', ({ params, response }) => {
      calls.push(`stop ${params.contact_id}`)
      return response(200).json(contact({ id: params.contact_id as string }))
    }),
  )
  const { queryClient } = withQueryClient()
  const router = createRouter({
    routeTree,
    history: createMemoryHistory({ initialEntries: ['/keep-in-touch'] }),
    context: { api: testApi(), config: { apiUrl: 'http://api.test' }, queryClient } as never,
  })
  render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  )
  return { calls, router }
}

vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener: () => undefined, removeEventListener: () => undefined }))

describe('keep in touch page', () => {
  test('says nobody is due when the list is empty', async () => {
    open([])
    expect(await screen.findByText('Nobody is due.', undefined, { timeout: 5000 })).toBeInTheDocument()
  }, 20000)

  test('shows the days, the last topic and why, and badges a reactivation', async () => {
    open([
      keepInTouchRow(),
      keepInTouchRow({
        contact: contact({ id: 'contact-2', name: 'Peter Gruber' }),
        reasons: ['revisit_deal'],
        lost_deal: { id: 'deal-9', title: 'Framework', lost_category: 'timing', revisit_at: '2026-08-01' },
      }),
    ])
    const maria = (await screen.findByText('Maria Huber', undefined, { timeout: 5000 })).closest('li')!
    expect(maria).toHaveTextContent('95 days since the last contact')
    expect(maria).toHaveTextContent('About the framework contract')
    expect(maria).toHaveTextContent('No contact for 90 days')
    expect(within(maria).queryByText('Reactivate')).not.toBeInTheDocument()

    const peter = screen.getByText('Peter Gruber').closest('li')!
    expect(within(peter).getByText('Reactivate')).toBeInTheDocument()
    expect(within(peter).getByRole('link', { name: 'Lost: Framework' })).toHaveAttribute('href', '/deals/deal-9')
  }, 20000)

  test('"Logged contact" opens the interaction form for the contact and the lost deal', async () => {
    open([
      keepInTouchRow({
        reasons: ['revisit_deal'],
        lost_deal: { id: 'deal-9', title: 'Framework', lost_category: null, revisit_at: '2026-08-01' },
      }),
    ])
    const link = await screen.findByRole('link', { name: 'Logged contact' }, { timeout: 5000 })
    expect(link.getAttribute('href')).toBe('/interactions/new?contactId=contact-1&dealId=deal-9')
  }, 20000)

  test('snoozing acts at once', async () => {
    const { calls } = open([keepInTouchRow()])
    await userEvent.click(await screen.findByRole('button', { name: 'Snooze 30 days' }, { timeout: 5000 }))
    await waitFor(() => expect(calls).toEqual(['snooze contact-1']))
  }, 20000)

  test('stopping asks first, and nothing is sent until it is confirmed', async () => {
    const { calls } = open([keepInTouchRow()])
    await userEvent.click(await screen.findByRole('button', { name: 'Stop' }, { timeout: 5000 }))
    const dialog = await screen.findByRole('dialog')
    expect(dialog).toHaveTextContent('Maria Huber is taken off the list')
    expect(calls).toEqual([])

    await userEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(calls).toEqual([])

    await userEvent.click(screen.getByRole('button', { name: 'Stop' }))
    await userEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Stop' }))
    await waitFor(() => expect(calls).toEqual(['stop contact-1']))
  }, 20000)
})
