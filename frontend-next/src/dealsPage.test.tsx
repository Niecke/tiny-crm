import { QueryClientProvider } from '@tanstack/react-query'
import { createMemoryHistory, createRouter, RouterProvider } from '@tanstack/react-router'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { ReactNode } from 'react'
import { describe, expect, test, vi } from 'vitest'
import type { DealRead } from './api/types'
import { formatDay } from './format'
import { routeTree } from './routeTree.gen'
import { deal, me } from './test/fixtures'
import { withQueryClient } from './test/query'
import { http, server, testApi } from './test/server'

vi.mock('./components/AppShell', () => ({ AppShell: ({ children }: { children: ReactNode }) => <>{children}</> }))
vi.mock('./theme', async (importOriginal) => ({ ...(await importOriginal<object>()), useAppliedTheme: () => undefined }))
vi.mock('./token', async (importOriginal) => ({ ...(await importOriginal<object>()), getToken: () => 'token' }))
vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener: () => undefined, removeEventListener: () => undefined }))
// jsdom lacks both: useSelectedTabInView calls one, the router the other.
vi.stubGlobal('scrollTo', () => undefined)
HTMLElement.prototype.scrollIntoView = () => undefined

const TIMEOUT = 20000
const wait = { timeout: 5000 }

const page = <T,>(items: T[]) => ({ items, total: items.length, skip: 0, limit: 25 })

function open(d: DealRead, search = '?view=list') {
  server.use(
    http.get('/users/me', ({ response }) => response(200).json(me())),
    http.get('/deals/', ({ response }) => response(200).json(page([d]))),
    // What the deal page loads once a row is opened.
    http.get('/deals/{deal_id}', ({ response }) => response(200).json(d)),
    http.get('/tasks/', ({ response }) => response(200).json(page([]))),
    http.get('/interactions/', ({ response }) => response(200).json(page([]))),
    http.get('/documents/', ({ response }) => response(200).json(page([]))),
    http.get('/letters/', ({ response }) => response(200).json(page([]))),
    http.get('/projects/', ({ response }) => response(200).json(page([]))),
    http.get('/notes/', ({ response }) => response(200).json(page([]))),
    http.get('/sequences/enrollments', ({ response }) => response(200).json(page([]))),
    http.get('/sequences/templates', ({ response }) => response(200).json(page([]))),
  )
  const { queryClient } = withQueryClient()
  const router = createRouter({
    routeTree,
    history: createMemoryHistory({ initialEntries: [`/deals${search}`] }),
    context: { api: testApi(), config: { apiUrl: 'http://api.test' }, queryClient } as never,
  })
  render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  )
  return router
}

// jsdom applies no stylesheet, so the columns are there too: only look at the
// phone line.
async function facts() {
  const row = await screen.findByRole('row', { name: /Platform migration/ }, wait)
  const line = row.querySelector('.deal-list-facts')!
  return [...line.children].map((child) => child.textContent)
}

describe('deal list on a phone', () => {
  test(
    'shows the stage, value and expected close date',
    async () => {
      open(deal({ stage: 'negotiation', fixed_value: '120000', expected_value: '120000', expected_close_date: '2026-11-30' }))
      expect(await facts()).toEqual(['Negotiation', '120,000.00 EUR', `by ${formatDay('2026-11-30')}`])
    },
    TIMEOUT,
  )

  test(
    'shows an open-ended rate as such',
    async () => {
      open(deal({ value_type: 'rate_based', rate: '120', rate_unit: 'hour', is_open_ended: true }))
      expect(await facts()).toEqual(['Lead', '120.00 EUR/hour · open-ended'])
    },
    TIMEOUT,
  )

  test(
    'leaves out a missing value and date',
    async () => {
      open(deal())
      expect(await facts()).toEqual(['Lead'])
    },
    TIMEOUT,
  )

  test(
    'shows the revisit date in the revisit scope',
    async () => {
      open(
        deal({ stage: 'lost', is_open: false, expected_close_date: '2026-11-30', revisit_at: '2026-08-01' }),
        '?view=list&scope=revisit',
      )
      expect(await facts()).toEqual(['Lost', `revisit ${formatDay('2026-08-01')}`])
    },
    TIMEOUT,
  )

  test(
    'tapping a row opens the deal and keeps the filters',
    async () => {
      const router = open(deal())
      await userEvent.click(await screen.findByRole('row', { name: /Platform migration/ }, wait))
      await waitFor(() => expect(router.state.location.pathname).toBe('/deals/deal-1'), wait)
      expect(router.state.location.search).toEqual({ view: 'list' })
    },
    TIMEOUT,
  )
})
