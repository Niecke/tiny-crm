import { QueryClientProvider } from '@tanstack/react-query'
import { createMemoryHistory, createRouter, RouterProvider } from '@tanstack/react-router'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { ReactNode } from 'react'
import { describe, expect, test, vi } from 'vitest'
import { endOfLocalDay, formatDay } from './format'
import { routeTree } from './routeTree.gen'
import { snoozeDays } from './tasks'
import { me, task } from './test/fixtures'
import { withQueryClient } from './test/query'
import { http, server, testApi } from './test/server'

vi.mock('./components/AppShell', () => ({ AppShell: ({ children }: { children: ReactNode }) => <>{children}</> }))
vi.mock('./theme', async (importOriginal) => ({ ...(await importOriginal<object>()), useAppliedTheme: () => undefined }))
vi.mock('./token', async (importOriginal) => ({ ...(await importOriginal<object>()), getToken: () => 'token' }))
vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener: () => undefined, removeEventListener: () => undefined }))

function open({ done = false } = {}) {
  const sent: unknown[] = []
  let isDone = done
  server.use(
    http.get('/users/me', ({ response }) => response(200).json(me())),
    http.get('/tags', ({ response }) => response(200).json([])),
    http.get('/tasks/', ({ request, response }) => {
      const listed = !isDone || new URL(request.url).searchParams.has('include_done')
      const items = listed ? [task({ done: isDone })] : []
      return response(200).json({ items, total: items.length, skip: 0, limit: 25 })
    }),
    http.patch('/tasks/{task_id}', async ({ request, response }) => {
      const body = await request.json()
      sent.push(body)
      isDone = body.done ?? isDone
      return response(200).json(task({ done: isDone }))
    }),
  )
  const { queryClient } = withQueryClient()
  const router = createRouter({
    routeTree,
    history: createMemoryHistory({ initialEntries: [done ? '/tasks?done=true' : '/tasks'] }),
    context: { api: testApi(), config: { apiUrl: 'http://api.test' }, queryClient } as never,
  })
  render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  )
  return { sent }
}

const snoozeButton = () => screen.findByRole('button', { name: 'Snooze “Send the offer”' }, { timeout: 5000 })

describe('task list', () => {
  test('a ticked task can be taken back', async () => {
    const { sent } = open()
    await userEvent.click(
      await screen.findByRole('checkbox', { name: 'Mark “Send the offer” as done' }, { timeout: 5000 }),
    )
    expect(await screen.findByText('Nothing outstanding.')).toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: 'Undo' }))
    expect(await screen.findByRole('link', { name: 'Send the offer' })).toBeInTheDocument()
    expect(sent).toEqual([{ done: true }, { done: false }])
  }, 20000)

  test('a preset snooze sends only the due date and names the day', async () => {
    const { sent } = open()
    await userEvent.click(await snoozeButton())
    await userEvent.click(await screen.findByRole('menuitem', { name: /^Next Monday/ }))

    const day = snoozeDays(null, new Date()).nextMonday
    expect(await screen.findByRole('status')).toHaveTextContent(`“Send the offer” is snoozed to ${formatDay(day)}.`)
    expect(sent).toEqual([{ due_date: endOfLocalDay(day) }])
  }, 20000)

  test('a picked date', async () => {
    const { sent } = open()
    await userEvent.click(await snoozeButton())
    await userEvent.click(await screen.findByRole('menuitem', { name: 'Pick a date…' }))

    const dialog = await screen.findByRole('dialog')
    const submit = within(dialog).getByRole('button', { name: 'Snooze' })
    expect(submit).toBeDisabled()
    await userEvent.click(within(dialog).getByRole('spinbutton', { name: /month/ }))
    await userEvent.keyboard('03152099')
    await userEvent.click(submit)

    await waitFor(() => expect(sent).toEqual([{ due_date: endOfLocalDay('2099-03-15') }]))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  }, 20000)

  test('a done task has no Snooze', async () => {
    open({ done: true })
    await screen.findByRole('link', { name: 'Send the offer' }, { timeout: 5000 })
    expect(screen.queryByRole('button', { name: /^Snooze/ })).not.toBeInTheDocument()
  }, 20000)
})
