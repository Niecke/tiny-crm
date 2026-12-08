import { CalendarDate } from '@internationalized/date'
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest'
import type { InteractionRead } from '../api/types'
import { withQueryClient } from '../test/query'
import { http, server, testApi } from '../test/server'
import { startOfWeekMonday } from '../interactions'
import { InteractionWeek } from './InteractionWeek'

vi.mock('@tanstack/react-router', () => ({
  useRouteContext: () => ({ api: testApi() }),
  Link: ({ children, params, className }: { children: ReactNode; params?: Record<string, string>; className?: string }) => (
    <a href={`/${Object.values(params ?? {}).join('/')}`} className={className}>
      {children}
    </a>
  ),
}))

const interaction = (overrides: Partial<InteractionRead>): InteractionRead =>
  ({
    id: 'i-1',
    kind: 'call',
    subject: 'Kickoff call',
    occurred_at: '2026-06-17T10:00:00Z',
    done: false,
    notes: null,
    tags: [],
    contact_ids: [],
    organization_ids: [],
    deal_ids: [],
    project_ids: [],
    ...overrides,
  }) as InteractionRead

function serve(items: InteractionRead[]) {
  const ranges: { after: string | null; before: string | null }[] = []
  server.use(
    http.get('/interactions/', ({ query, response }) => {
      ranges.push({ after: query.get('occurred_after'), before: query.get('occurred_before') })
      return response(200).json({ items, total: items.length, skip: 0, limit: 200 })
    }),
  )
  return ranges
}

const columns = () => [...document.querySelectorAll<HTMLElement>('.week-day')]
const columnOf = (element: Element | null) => element?.closest('.week-day')

beforeEach(() => {
  // Wednesday 17 June 2026: its week runs from Monday 15 to Sunday 21 June.
  vi.useFakeTimers({ toFake: ['Date'], now: new Date('2026-06-17T09:00:00Z') })
})
afterEach(() => vi.useRealTimers())

describe('startOfWeekMonday', () => {
  test('is the Monday on or before the day', () => {
    expect(startOfWeekMonday(new CalendarDate(2026, 6, 17)).toString()).toBe('2026-06-15')
    expect(startOfWeekMonday(new CalendarDate(2026, 6, 15)).toString()).toBe('2026-06-15')
    expect(startOfWeekMonday(new CalendarDate(2026, 6, 21)).toString()).toBe('2026-06-15')
    expect(startOfWeekMonday(new CalendarDate(2026, 3, 1)).toString()).toBe('2026-02-23')
  })
})

describe('InteractionWeek', () => {
  test('shows seven columns from Monday to Sunday', async () => {
    const ranges = serve([])
    const { wrapper } = withQueryClient()
    render(<InteractionWeek timezone="UTC" />, { wrapper })

    expect(columns()).toHaveLength(7)
    expect(columns()[0].querySelector('h3')?.textContent).toMatch(/Mon.*15/)
    expect(columns()[6].querySelector('h3')?.textContent).toMatch(/Sun.*21/)
    // It asks for exactly that week.
    await vi.waitFor(() => expect(ranges).toHaveLength(1))
    expect(ranges[0].after).toBe('2026-06-15T00:00:00.000Z')
    expect(ranges[0].before).toBe('2026-06-21T23:59:59.999Z')
  })

  test('lists an entry under its day with time, kind and a link', async () => {
    serve([interaction({ id: 'a', occurred_at: '2026-06-17T10:00:00Z', subject: 'Kickoff call', kind: 'meeting' })])
    const { wrapper } = withQueryClient()
    render(<InteractionWeek timezone="UTC" />, { wrapper })

    const link = await screen.findByRole('link', { name: /Kickoff call/ })
    expect(link).toHaveAttribute('href', '/a')
    expect(link).toHaveTextContent('Meeting')
    expect(columnOf(link)).toBe(columns()[2])
  })

  test('files an entry under the day of the timezone its time is shown in', async () => {
    // 22:30 UTC on Wednesday is 00:30 on Thursday in Berlin, whatever the browser's zone.
    serve([interaction({ id: 'a', occurred_at: '2026-06-17T22:30:00Z' })])
    const { wrapper } = withQueryClient()
    render(<InteractionWeek timezone="Europe/Berlin" />, { wrapper })

    const link = await screen.findByRole('link', { name: /Kickoff call/ })
    expect(columnOf(link)).toBe(columns()[3])
  })

  test('marks a planned entry apart from a logged one', async () => {
    serve([
      interaction({ id: 'past', subject: 'Done call', occurred_at: '2026-06-16T10:00:00Z' }),
      interaction({ id: 'future', subject: 'Next call', occurred_at: '2026-06-19T10:00:00Z' }),
    ])
    const { wrapper } = withQueryClient()
    render(<InteractionWeek timezone="UTC" />, { wrapper })

    const planned = await screen.findByRole('link', { name: /Next call/ })
    const logged = screen.getByRole('link', { name: /Done call/ })
    expect(planned.parentElement?.querySelector('.calendar-dot')).toHaveAttribute('data-state', 'planned')
    expect(logged.parentElement?.querySelector('.calendar-dot')).toHaveAttribute('data-state', 'logged')
  })

  test('moves between weeks and back with Today', async () => {
    const ranges = serve([])
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    const { wrapper } = withQueryClient()
    render(<InteractionWeek timezone="UTC" />, { wrapper })

    const today = screen.getByRole('button', { name: 'Today' })
    expect(today).toBeDisabled()
    await user.click(screen.getByRole('button', { name: 'Next week' }))
    expect(columns()[0].querySelector('h3')?.textContent).toMatch(/22/)
    expect(today).toBeEnabled()
    await user.click(screen.getByRole('button', { name: 'Previous week' }))
    await user.click(screen.getByRole('button', { name: 'Previous week' }))
    expect(columns()[0].querySelector('h3')?.textContent).toMatch(/8/)
    await user.click(today)
    expect(columns()[0].querySelector('h3')?.textContent).toMatch(/15/)

    await vi.waitFor(() => expect(ranges.length).toBeGreaterThanOrEqual(3))
  })

  test('says so when the interactions cannot be loaded', async () => {
    server.use(http.get('/interactions/', ({ response }) => response(422).json({ detail: 'Boom' } as never)))
    const { wrapper } = withQueryClient()
    render(<InteractionWeek timezone="UTC" />, { wrapper })

    expect(await screen.findByText(/boom/i)).toBeInTheDocument()
    expect(within(columns()[0]).queryByRole('link')).toBeNull()
  })
})
