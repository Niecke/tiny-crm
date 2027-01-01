import { QueryClientProvider } from '@tanstack/react-query'
import { createMemoryHistory, createRouter, RouterProvider } from '@tanstack/react-router'
import { act, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { delay, HttpResponse } from 'msw'
import type { ReactNode } from 'react'
import { describe, expect, test, vi } from 'vitest'
import type { BriefingRead, BriefingTask } from './api/types'
import { routeTree } from './routeTree.gen'
import { me } from './test/fixtures'
import { withQueryClient } from './test/query'
import { http, server, testApi } from './test/server'

vi.mock('./components/AppShell', () => ({ AppShell: ({ children }: { children: ReactNode }) => <>{children}</> }))
vi.mock('./theme', async (importOriginal) => ({ ...(await importOriginal<object>()), useAppliedTheme: () => undefined }))
vi.mock('./token', async (importOriginal) => ({ ...(await importOriginal<object>()), getToken: () => 'token' }))

const TIMEOUT = 20000
const wait = { timeout: 5000 }

const briefingTask = (overrides: Partial<BriefingTask>): BriefingTask => ({
  id: 'task-1',
  title: 'Send the offer',
  due_date: '2026-10-01',
  days_late: 0,
  priority: 0,
  contact_name: null,
  deal_title: null,
  sequence_step: null,
  sequence_step_count: null,
  repeats: false,
  ...overrides,
})

const briefing: BriefingRead = {
  date: '2026-10-01',
  timezone: 'Europe/Vienna',
  overdue_tasks: [briefingTask({ id: 'task-1', title: 'Overdue call', days_late: 2 })],
  tasks_today: [briefingTask({ id: 'task-2', title: 'Due offer' })],
  interactions_today: [],
  unconfirmed_interactions: [],
  watches_due: [],
  stalled_deals: [],
  overdue_deals: [],
  tender_deadlines: [],
  revisit_deals: [],
  keep_in_touch: [],
  keep_in_touch_total: 0,
  sequences_replied: [],
  sequence_steps_due: 0,
  retention_pending: 0,
}

const page = { items: [], total: 0, skip: 0, limit: 25 }

// The figures stay loading unless a test fails them: their regions render
// either way.
function open({ wide, metricsFail = false }: { wide: boolean; metricsFail?: boolean }) {
  let matches = wide
  const listeners = new Set<() => void>()
  vi.stubGlobal('matchMedia', () => ({
    get matches() {
      return matches
    },
    addEventListener: (_: string, listener: () => void) => listeners.add(listener),
    removeEventListener: (_: string, listener: () => void) => listeners.delete(listener),
  }))
  server.use(
    http.get('/users/me', ({ response }) => response(200).json(me())),
    http.get('/briefing/', ({ response }) => response(200).json(briefing)),
    http.get('/metrics/dashboard', async ({ response }) => {
      if (metricsFail) return response.untyped(HttpResponse.json({ detail: 'boom' }, { status: 500 }))
      await delay('infinite')
      return response.untyped(HttpResponse.json({}))
    }),
    http.get('/deals/', ({ response }) => response(200).json(page)),
    http.get('/keep-in-touch/', ({ response }) => response(200).json(page)),
    http.get('/interactions/', ({ response }) => response(200).json(page)),
  )
  const { queryClient } = withQueryClient()
  const router = createRouter({
    routeTree,
    history: createMemoryHistory({ initialEntries: ['/'] }),
    context: { api: testApi(), config: { apiUrl: 'http://api.test' }, queryClient } as never,
  })
  render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  )
  return {
    resize: (next: boolean) =>
      act(() => {
        matches = next
        listeners.forEach((listener) => listener())
      }),
  }
}

// The labelled sections of the dashboard, in document order.
const REGIONS = ['Numbers', 'New deals per week', 'Today', 'Waiting', 'Calendar']
const regions = () =>
  Array.from(document.querySelectorAll('[aria-label]'))
    .map((el) => el.getAttribute('aria-label')!)
    .filter((label) => REGIONS.includes(label))

const tasksListed = async () => {
  expect(await screen.findByRole('link', { name: 'Overdue call' }, wait)).toBeInTheDocument()
  expect(screen.getByRole('link', { name: 'Due offer' })).toBeInTheDocument()
}

describe('dashboard', () => {
  test(
    "on a phone today's list comes before the figures",
    async () => {
      open({ wide: false })
      await tasksListed()
      expect(regions()).toEqual(['Today', 'Waiting', 'Numbers', 'New deals per week', 'Calendar'])
    },
    TIMEOUT,
  )

  test(
    "on a wide screen the figures come before today's list",
    async () => {
      open({ wide: true })
      await tasksListed()
      expect(regions()).toEqual(['Numbers', 'New deals per week', 'Today', 'Waiting', 'Calendar'])
    },
    TIMEOUT,
  )

  test(
    'changing the width keeps the browsed month and the open day',
    async () => {
      const user = userEvent.setup()
      const { resize } = open({ wide: false })
      await tasksListed()
      const month = () => screen.getByRole('heading', { level: 2, name: /\d{4}/ }).textContent
      const current = month()
      await user.click(screen.getByRole('button', { name: 'Next month' }))
      const browsed = month()
      expect(browsed).not.toBe(current)

      resize(true)
      expect(regions()[0]).toBe('Numbers')
      expect(month()).toBe(browsed)

      await user.click(screen.getByRole('button', { name: /15,/ }))
      expect(await screen.findByRole('dialog', { name: /Interactions on .*15/ })).toBeInTheDocument()

      resize(false)
      expect(regions()[0]).toBe('Today')
      expect(await screen.findByRole('dialog', { name: /Interactions on .*15/ })).toBeInTheDocument()
    },
    TIMEOUT,
  )

  test(
    "on a phone failing figures leave today's list first",
    async () => {
      open({ wide: false, metricsFail: true })
      await tasksListed()
      const error = await screen.findByText(/Numbers unavailable/, undefined, wait)
      const today = screen.getByRole('region', { name: 'Today' })
      expect(today.compareDocumentPosition(error) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    },
    TIMEOUT,
  )
})
