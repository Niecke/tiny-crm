import { QueryClientProvider } from '@tanstack/react-query'
import { createMemoryHistory, createRouter, RouterProvider } from '@tanstack/react-router'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { HttpResponse } from 'msw'
import { afterEach, describe, expect, test, vi } from 'vitest'
import { routeTree } from '../routeTree.gen'
import { me } from '../test/fixtures'
import { withQueryClient } from '../test/query'
import { http, server, testApi } from '../test/server'

vi.mock('../theme', async (importOriginal) => ({ ...(await importOriginal<object>()), useAppliedTheme: () => undefined }))
vi.mock('../token', async (importOriginal) => ({ ...(await importOriginal<object>()), getToken: () => 'token' }))
vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener: () => undefined, removeEventListener: () => undefined }))

afterEach(() => localStorage.clear())

const slow = { timeout: 5000 }

type Counts = { tasks: number; approvals: number; inbox: number; watches: number; retention: number }

const some: Counts = { tasks: 1, approvals: 2, inbox: 3, watches: 4, retention: 5 }
const none: Counts = { tasks: 0, approvals: 0, inbox: 0, watches: 0, retention: 0 }

// Opens the data retention page, the simplest there is, inside the real shell,
// and returns the desktop sidebar once it is there, with the router.
async function open(counts: Counts = some) {
  const page = (total: number) => HttpResponse.json({ items: [], total, skip: 0, limit: 1 })
  server.use(
    http.get('/users/me', ({ response }) => response(200).json(me())),
    http.get('/captures/count', ({ response }) => response(200).json({ new: counts.inbox })),
    http.get('/proposals/count', ({ response }) => response(200).json({ pending: counts.approvals })),
    http.get('/retention/count', ({ response }) => response(200).json({ pending: counts.retention })),
    http.get('/tasks/', ({ response }) => response.untyped(page(counts.tasks))),
    http.get('/watches/', ({ response }) => response.untyped(page(counts.watches))),
    http.get('/retention/', ({ response }) => response.untyped(page(0))),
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
  const sidebar = await screen.findByRole('complementary', undefined, slow)
  // Every count has arrived once nothing is being fetched any more.
  await waitFor(() => expect(queryClient.isFetching()).toBe(0), slow)
  return { ...within(sidebar), router }
}

type Sidebar = Omit<Awaited<ReturnType<typeof open>>, 'router'>

const heading = (scope: Sidebar, name: string) => scope.getByRole('button', { name: new RegExp(`^${name}`) })

const groups = (scope: Sidebar) =>
  scope.getAllByRole('heading', { level: 2 }).map((h) => ({
    label: h.textContent,
    links: within(h.closest<HTMLElement>('.nav-group')!)
      .queryAllByRole('link', { hidden: true })
      .map((a) => [a.firstChild?.textContent, a.getAttribute('href')]),
  }))

describe('sidebar', () => {
  test('lists every page in five groups', async () => {
    const sidebar = await open(none)
    expect(groups(sidebar)).toEqual([
      {
        label: 'Today',
        links: [
          ['Dashboard', '/'],
          ['Tasks', '/tasks'],
          ['Keep in touch', '/keep-in-touch'],
          ['Approvals', '/approvals'],
          ['Inbox', '/inbox'],
        ],
      },
      {
        label: 'Sales',
        links: [
          ['Leads', '/leads'],
          ['Deals', '/deals'],
          ['Sequences', '/sequences'],
          ['Numbers', '/numbers'],
        ],
      },
      {
        label: 'Relationships',
        links: [
          ['Organizations', '/organizations'],
          ['Contacts', '/contacts'],
          ['Interactions', '/interactions'],
          ['Documents', '/documents'],
        ],
      },
      {
        label: 'Business',
        links: [
          ['Projects', '/projects'],
          ['Profiles & listings', '/profiles'],
          ['Watches', '/watches'],
        ],
      },
      {
        label: 'Admin',
        links: [
          ['Data retention', '/retention'],
          ['Account', '/account'],
          ['System', '/system'],
        ],
      },
    ])
  }, 20000)

  test('keeps each count on its entry', async () => {
    const sidebar = await open()
    for (const [entry, label] of [
      ['Tasks', '1 due'],
      ['Approvals', '2 pending'],
      ['Inbox', '3 waiting'],
      ['Watches', '4 due'],
      ['Data retention', '5 due for deletion'],
    ]) {
      const link = sidebar.getByRole('link', { name: new RegExp(`^${entry}`) })
      expect(within(link).getByLabelText(label)).toBeInTheDocument()
    }
  }, 20000)

  test('adds up the counts on a collapsed group only', async () => {
    const sidebar = await open()
    const today = heading(sidebar, 'Today')
    expect(today).toHaveAttribute('aria-expanded', 'true')
    expect(within(today).queryByLabelText(/open$/)).not.toBeInTheDocument()

    await userEvent.click(today)
    expect(today).toHaveAttribute('aria-expanded', 'false')
    expect(within(today).getByLabelText('6 open')).toHaveTextContent('6')

    today.focus()
    await userEvent.keyboard('{Enter}')
    expect(today).toHaveAttribute('aria-expanded', 'true')
    expect(within(today).queryByLabelText(/open$/)).not.toBeInTheDocument()
  }, 20000)

  test('shows no sum when nothing is waiting', async () => {
    const sidebar = await open(none)
    const today = heading(sidebar, 'Today')
    await userEvent.click(today)
    expect(within(today).queryByLabelText(/open$/)).not.toBeInTheDocument()
  }, 20000)

  test('starts with a stored group collapsed', async () => {
    localStorage.setItem('tinycrm.nav-collapsed', '["business"]')
    const sidebar = await open()
    expect(heading(sidebar, 'Business')).toHaveAttribute('aria-expanded', 'false')
    expect(within(heading(sidebar, 'Business')).getByLabelText('4 open')).toBeInTheDocument()
    expect(heading(sidebar, 'Sales')).toHaveAttribute('aria-expanded', 'true')
  }, 20000)

  test('opens the group of the current page, which can still be closed by hand', async () => {
    localStorage.setItem('tinycrm.nav-collapsed', '["admin"]')
    const sidebar = await open()
    const admin = heading(sidebar, 'Admin')
    expect(admin).toHaveAttribute('aria-expanded', 'true')
    expect(localStorage.getItem('tinycrm.nav-collapsed')).toBe('["admin"]')

    admin.focus()
    await userEvent.keyboard('{Enter}')
    expect(admin).toHaveAttribute('aria-expanded', 'false')
    await userEvent.keyboard(' ')
    expect(admin).toHaveAttribute('aria-expanded', 'true')
  }, 20000)

  test('shows the same groups and state in the phone menu', async () => {
    const sidebar = await open()
    await userEvent.click(heading(sidebar, 'Sales'))
    await userEvent.click(screen.getByRole('button', { name: /^Menu/ }))
    const dialog = await screen.findByRole('dialog', { name: 'Menu' })
    const menu = within(dialog)
    expect(menu.getAllByRole('heading', { level: 2 }).map((h) => h.textContent)).toEqual([
      'Today',
      'Sales',
      'Relationships',
      'Business',
      'Admin',
    ])
    expect(heading(menu, 'Sales')).toHaveAttribute('aria-expanded', 'false')

    await userEvent.click(heading(menu, 'Sales'))
    expect(heading(menu, 'Sales')).toHaveAttribute('aria-expanded', 'true')
    expect(dialog).toBeInTheDocument()

    await userEvent.click(menu.getByRole('link', { name: 'Leads' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    // The leads page loads lazily: left running, it finishes after jsdom is gone.
    await waitFor(() => expect(sidebar.router.state.status).toBe('idle'), slow)
    expect(sidebar.router.state.location.pathname).toBe('/leads')
  }, 20000)
})
