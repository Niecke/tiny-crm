import { QueryClientProvider } from '@tanstack/react-query'
import { createMemoryHistory, createRouter, RouterProvider } from '@tanstack/react-router'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { ReactNode } from 'react'
import { describe, expect, test, vi } from 'vitest'
import type { BriefingRead, BriefingTask, TaskSequenceRead } from './api/types'
import { endOfLocalDay } from './format'
import { routeTree } from './routeTree.gen'
import { snoozeDays } from './tasks'
import { me, task } from './test/fixtures'
import { withQueryClient } from './test/query'
import { http, server, testApi } from './test/server'

vi.mock('./components/AppShell', () => ({ AppShell: ({ children }: { children: ReactNode }) => <>{children}</> }))
vi.mock('./components/NumbersSummary', () => ({ NumbersSummary: () => null, WeeklyDealsPanel: () => null }))
vi.mock('./components/InteractionCalendar', () => ({ InteractionCalendar: () => null, useCalendarView: () => ({}) }))
vi.mock('./theme', async (importOriginal) => ({ ...(await importOriginal<object>()), useAppliedTheme: () => undefined }))
vi.mock('./token', async (importOriginal) => ({ ...(await importOriginal<object>()), getToken: () => 'token' }))
vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener: () => undefined, removeEventListener: () => undefined }))

const row: BriefingTask = {
  id: 'task-1',
  title: 'Send the offer',
  due_date: '2026-09-01T21:59:00Z',
  priority: 0,
  contact_name: null,
  deal_title: null,
  repeats: false,
  sequence_step: null,
  sequence_step_count: null,
  days_late: 3,
}

// A briefing that lists the task while it is open and due by now.
type Setup = { sequence?: TaskSequenceRead; step?: boolean; fails?: boolean; keeps?: boolean }

function open({ sequence, step, fails, keeps }: Setup = {}) {
  const sent: unknown[] = []
  let listed = true
  server.use(
    http.get('/users/me', ({ response }) => response(200).json(me())),
    http.get('/deals/', ({ response }) => response(200).json({ items: [], total: 0, skip: 0, limit: 1 })),
    http.get('/keep-in-touch/', ({ response }) => response(200).json({ items: [], total: 0, skip: 0, limit: 25 })),
    http.get('/briefing/', ({ response }) =>
      response(200).json({
        date: '2026-09-04',
        timezone: 'Europe/Vienna',
        overdue_tasks: listed ? [row] : [],
        tasks_today: [],
        interactions_today: [],
        unconfirmed_interactions: [],
        watches_due: [],
        retention_pending: 0,
      } as unknown as BriefingRead),
    ),
    http.patch('/tasks/{task_id}', async ({ request, response }) => {
      const body = await request.json()
      sent.push(body)
      if (fails) return response.untyped(Response.json({ detail: 'No luck' }, { status: 422 }))
      listed = keeps || body.done === false
      return response(200).json({ ...task({ done: body.done === true }), sequence, is_sequence_step: step || !!sequence })
    }),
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
  return { sent }
}

const tick = async () =>
  userEvent.click(await screen.findByRole('checkbox', { name: 'Mark “Send the offer” as done' }, { timeout: 5000 }))
const snoozeTomorrow = async () => {
  await userEvent.click(await screen.findByRole('button', { name: 'Snooze “Send the offer”' }, { timeout: 5000 }))
  await userEvent.click(await screen.findByRole('menuitem', { name: /^Tomorrow/ }))
}
const link = () => screen.queryByRole('link', { name: 'Send the offer' })

describe('dashboard tasks', () => {
  test('ticking takes the row and the count away, and Undo brings them back', async () => {
    const { sent } = open()
    await tick()

    expect(await screen.findByText('Nothing due today.')).toBeInTheDocument()
    expect(link()).not.toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: /Tasks/ })).not.toBeInTheDocument()
    expect(screen.getByRole('status')).toHaveTextContent('“Send the offer” is done.')

    await userEvent.click(screen.getByRole('button', { name: 'Undo' }))
    expect(await screen.findByRole('link', { name: 'Send the offer' })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Tasks 1' })).toBeInTheDocument()
    expect(sent).toEqual([{ done: true }, { done: false }])
    expect(screen.queryByRole('status')).not.toBeInTheDocument()
  }, 20000)

  test('a sequence step says what came of it and offers no Undo', async () => {
    open({ sequence: { template_name: 'Outreach', status: 'completed', next_task: null, deal_lost: false } })
    await tick()
    expect(await screen.findByText('Outreach has run out.')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Undo' })).not.toBeInTheDocument()
  }, 20000)

  test('a re-ticked sequence step, which moves nothing on, offers no Undo either', async () => {
    open({ step: true })
    await tick()
    expect(await screen.findByText('Nothing due today.')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Undo' })).not.toBeInTheDocument()
  }, 20000)

  test('a failed Undo says so and keeps the button', async () => {
    open()
    await tick()
    const undo = await screen.findByRole('button', { name: 'Undo' })
    server.use(http.patch('/tasks/{task_id}', ({ response }) => response.untyped(Response.json({ detail: 'No luck' }, { status: 422 }))))
    await userEvent.click(undo)
    expect(await screen.findByRole('alert')).toHaveTextContent('Could not update the task: No luck')
    expect(screen.getByRole('button', { name: 'Undo' })).toBeInTheDocument()
    expect(link()).not.toBeInTheDocument()
  }, 20000)

  test('a tick that fails after the next action has started is still reported', async () => {
    open({ keeps: true })
    await screen.findByRole('checkbox', { name: 'Mark “Send the offer” as done' }, { timeout: 5000 })
    let fail = () => {}
    const held = new Promise<void>((resolve) => (fail = resolve))
    server.use(
      http.patch('/tasks/{task_id}', async ({ request, response }) => {
        if (!('done' in (await request.json()))) return response(200).json(task())
        await held
        return response.untyped(Response.json({ detail: 'No luck' }, { status: 422 }))
      }),
    )
    await tick()
    await snoozeTomorrow()
    expect(await screen.findByRole('status')).toHaveTextContent('is snoozed to')
    fail()
    expect(await screen.findByRole('alert')).toHaveTextContent('Could not update the task: No luck')
  }, 20000)

  test('snoozing to tomorrow sends that day, and the row goes', async () => {
    const { sent } = open()
    await userEvent.click(await screen.findByRole('button', { name: 'Snooze “Send the offer”' }, { timeout: 5000 }))
    await userEvent.click(await screen.findByRole('menuitem', { name: /^Tomorrow/ }))

    await waitFor(() => expect(link()).not.toBeInTheDocument())
    expect(sent).toEqual([{ due_date: endOfLocalDay(snoozeDays(null, new Date()).tomorrow) }])
    expect(screen.getByRole('status')).toHaveTextContent('“Send the offer” is snoozed to')
  }, 20000)

  test('a failed tick says so and keeps the row', async () => {
    open({ fails: true })
    await tick()
    expect(await screen.findByRole('alert')).toHaveTextContent('Could not update the task: No luck')
    expect(link()).toBeInTheDocument()
    expect(screen.getByRole('checkbox', { name: 'Mark “Send the offer” as done' })).not.toBeChecked()
  }, 20000)

  test.each([
    ['tick', 'is done', tick],
    ['snooze', 'is snoozed to', () => snoozeTomorrow()],
  ])('a failed %s takes the notice of the one before away', async (_, notice, act) => {
    // Both tasks stay listed, so the second action has a row to fail on.
    open({ keeps: true })
    await act()
    expect(await screen.findByRole('status')).toHaveTextContent(notice)

    server.use(http.patch('/tasks/{task_id}', ({ response }) => response.untyped(Response.json({ detail: 'No luck' }, { status: 422 }))))
    await waitFor(() => expect(screen.getByRole('button', { name: 'Snooze “Send the offer”' })).toBeEnabled())
    await act()
    expect(await screen.findByRole('alert')).toHaveTextContent('No luck')
    expect(screen.queryByRole('status')).not.toBeInTheDocument()
  }, 20000)

  test('a failed snooze says so and keeps the row', async () => {
    open({ fails: true })
    await userEvent.click(await screen.findByRole('button', { name: 'Snooze “Send the offer”' }, { timeout: 5000 }))
    await userEvent.click(await screen.findByRole('menuitem', { name: /^\+1 week/ }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Could not snooze the task: No luck')
    expect(link()).toBeInTheDocument()
  }, 20000)
})
