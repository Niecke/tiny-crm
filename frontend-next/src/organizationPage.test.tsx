import { QueryClientProvider } from '@tanstack/react-query'
import { createMemoryHistory, createRouter, RouterProvider } from '@tanstack/react-router'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { HttpResponse } from 'msw'
import type { ReactNode } from 'react'
import { describe, expect, test, vi } from 'vitest'
import { routeTree } from './routeTree.gen'
import { contact, deal, interaction, me, organization, task } from './test/fixtures'
import { withQueryClient } from './test/query'
import { http, server, testApi } from './test/server'

vi.mock('./components/AppShell', () => ({
  AppShell: ({ children }: { children: ReactNode }) => <>{children}</>,
}))
vi.mock('./theme', async (importOriginal) => ({
  ...(await importOriginal<object>()),
  useAppliedTheme: () => undefined,
}))
vi.mock('./token', async (importOriginal) => ({
  ...(await importOriginal<object>()),
  getToken: () => 'token',
}))

const TIMEOUT = 20000
const wait = { timeout: 5000 }

const page = <T,>(items: T[], total = items.length) => ({ items, total, skip: 0, limit: 25 })

// The organization and everything linked to it, the paged lists holding more
// than one page. Returns the query of every request for one of those three.
function fakeApi() {
  const asked = { deals: [] as URLSearchParams[], tasks: [] as URLSearchParams[], interactions: [] as URLSearchParams[] }
  const query = (request: Request) => new URL(request.url).searchParams
  server.use(
    http.get('/users/me', ({ response }) => response(200).json(me())),
    http.get('/organizations/{organization_id}', ({ response }) => response(200).json(organization())),
    http.get('/organizations/{organization_id}/retention', ({ response }) =>
      response(200).json({ status: 'not_outreach', reasons: [], last_contact_on: '2026-09-01', due_on: '2027-09-01' }),
    ),
    http.get('/research/runs/latest', ({ response }) => response(200).json(null)),
    http.get('/profiles/', ({ response }) => response(200).json(page([]))),
    http.get('/contacts/', ({ response }) => response(200).json(page([contact()], 2))),
    http.get('/contacts/{contact_id}', ({ response }) => response(200).json(contact())),
    http.get('/documents/', ({ response }) => response(200).json(page([], 3))),
    http.get('/notes/', ({ response }) => response(200).json(page([], 4))),
    http.get('/deals/', ({ request, response }) => {
      asked.deals.push(query(request))
      const open = deal({ title: 'Open one', stage: 'proposal', contact_name: 'Maria Huber' })
      // Server order, not the alphabet's or the stages' of this page.
      const lost = deal({ id: 'deal-2', title: 'A lost one', stage: 'lost', closed_at: '2026-09-03T12:00:00Z' })
      return response(200).json(page([open, lost], 30))
    }),
    http.get('/tasks/', ({ request, response }) => {
      asked.tasks.push(query(request))
      return response(200).json(page([task()], 31))
    }),
    http.get('/interactions/', ({ request, response }) => {
      asked.interactions.push(query(request))
      return response(200).json(page([interaction({ contact_ids: ['contact-1'] })], 32))
    }),
  )
  return asked
}

function renderPage(search = '') {
  const { queryClient } = withQueryClient()
  const router = createRouter({
    routeTree,
    history: createMemoryHistory({ initialEntries: [`/organizations/org-1${search}`] }),
    context: { api: testApi(), config: { apiUrl: 'http://api.test' }, queryClient } as never,
  })
  render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  )
  return Object.assign(router, { queryClient })
}

const loaded = () => screen.findByRole('heading', { level: 1, name: 'ACME' }, wait)
const tab = (name: string) => screen.getByRole('tab', { name: new RegExp(`^${name}`) })
const openTab = (name: string) => userEvent.click(tab(name))
const countsOn = (name: string, count: number) =>
  waitFor(() => expect(tab(name)).toHaveTextContent(`${name}${count}`), wait)

describe('organization page', () => {
  vi.stubGlobal('matchMedia', () => ({
    matches: false,
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
  }))
  // jsdom lacks it and the router calls it.
  vi.stubGlobal('scrollTo', () => undefined)

  test(
    'all six counts show before a tab is opened, from the totals',
    async () => {
      const asked = fakeApi()
      renderPage()
      await loaded()
      expect(screen.getAllByRole('tab').map((t) => t.textContent?.replace(/\d+$/, ''))).toEqual([
        'Contacts',
        'Deals',
        'Tasks',
        'Interactions',
        'Documents',
        'Notes',
      ])
      expect(tab('Contacts')).toHaveAttribute('aria-selected', 'true')
      await countsOn('Contacts', 2)
      await countsOn('Deals', 30)
      await countsOn('Tasks', 31)
      await countsOn('Interactions', 32)
      await countsOn('Documents', 3)
      await countsOn('Notes', 4)

      expect(Object.fromEntries(asked.deals[0])).toMatchObject({
        organization_id: 'org-1',
        include_contacts: 'true',
        sort: 'open_first',
      })
      expect(asked.tasks[0].get('organization_id')).toBe('org-1')
      expect(Object.fromEntries(asked.interactions[0])).toMatchObject({
        organization_id: 'org-1',
        include_contacts: 'true',
      })
    },
    TIMEOUT,
  )

  test(
    'deals keep the server’s order and say their stage',
    async () => {
      fakeApi()
      renderPage('?tab=deals')
      await loaded()
      await screen.findByRole('link', { name: 'Open one' }, wait)
      expect(screen.getAllByRole('link', { name: /one$/ }).map((a) => a.textContent)).toEqual(['Open one', 'A lost one'])
      expect(screen.getByText('Proposal', { selector: '.badge' })).toBeInTheDocument()
      expect(screen.getByText('Lost', { selector: '.badge' })).toBeInTheDocument()
      expect(screen.getByText(/Maria Huber/)).toBeInTheDocument()
      expect(screen.getByText(/Closed .*2026/)).toBeInTheDocument()
    },
    TIMEOUT,
  )

  test(
    'an interaction logged on a contact names them as a link',
    async () => {
      fakeApi()
      renderPage('?tab=interactions')
      await loaded()
      expect(await screen.findByRole('link', { name: 'Maria Huber' }, wait)).toHaveAttribute(
        'href',
        '/contacts/contact-1',
      )
      expect(screen.getByRole('link', { name: 'Log interaction' })).toBeInTheDocument()
    },
    TIMEOUT,
  )

  test.each([
    ['Deals', 'deals'],
    ['Tasks', 'tasks'],
    ['Interactions', 'interactions'],
  ] as const)(
    'Next on %s asks for the second page',
    async (name, list) => {
      const asked = fakeApi()
      const router = renderPage()
      await loaded()
      await countsOn('Interactions', 32)
      await openTab(name)
      expect(router.state.location.search).toEqual({ tab: list })
      await userEvent.click(await screen.findByRole('button', { name: /Next/ }, wait))
      await waitFor(() => expect(asked[list].at(-1)?.get('skip')).toBe('25'), wait)
    },
    TIMEOUT,
  )

  test(
    'ticking a task off saves it and updates the list and the count',
    async () => {
      fakeApi()
      const sent: unknown[] = []
      let done = false
      server.use(
        http.get('/tasks/', ({ response }) => response(200).json(page(done ? [] : [task()]))),
        http.patch('/tasks/{task_id}', async ({ request, response }) => {
          sent.push(await request.clone().json())
          done = true
          return response(200).json({
            ...task({ done: true }),
            next_occurrence: task({ id: 'task-2', due_date: '2026-12-02T12:00:00Z' }),
          })
        }),
      )
      renderPage('?tab=tasks')
      await loaded()
      await countsOn('Tasks', 1)
      await userEvent.click(await screen.findByRole('checkbox', { name: 'Mark “Send the offer” as done' }, wait))
      expect(await screen.findByText('Nothing outstanding.', undefined, wait)).toBeInTheDocument()
      await countsOn('Tasks', 0)
      expect(screen.getByText(/Repeated: “Send the offer” is due again/)).toBeInTheDocument()
      await openTab('Deals')
      await openTab('Tasks')
      expect(screen.getByText(/Repeated: “Send the offer” is due again/)).toBeInTheDocument()
      expect(sent).toEqual([{ done: true }])
    },
    TIMEOUT,
  )

  test(
    'an emptied second page steps back, and is reachable once it has tasks again',
    async () => {
      fakeApi()
      let total = 26
      server.use(
        http.get('/tasks/', ({ request, response }) => {
          const second = new URL(request.url).searchParams.get('skip') === '25'
          const items = second ? (total > 25 ? [task({ id: 'task-26', title: 'The last one' })] : []) : [task()]
          return response(200).json(page(items, total))
        }),
        http.patch('/tasks/{task_id}', ({ response }) => {
          total = 25
          return response(200).json({ ...task({ id: 'task-26', done: true }), next_occurrence: null })
        }),
      )
      const { queryClient } = renderPage('?tab=tasks')
      await loaded()
      await userEvent.click(await screen.findByRole('button', { name: /Next/ }, wait))
      await userEvent.click(await screen.findByRole('checkbox', { name: 'Mark “The last one” as done' }, wait))
      expect(await screen.findByRole('checkbox', { name: 'Mark “Send the offer” as done' }, wait)).toBeInTheDocument()

      // Another task is added; away and back, as the user would see it.
      total = 26
      await openTab('Deals')
      await queryClient.invalidateQueries({ queryKey: ['tasks'] })
      await openTab('Tasks')
      await countsOn('Tasks', 26)
      await userEvent.click(await screen.findByRole('button', { name: /Next/ }, wait))
      expect(await screen.findByRole('checkbox', { name: 'Mark “The last one” as done' }, wait)).toBeInTheDocument()
    },
    TIMEOUT,
  )

  test(
    'a follow-up goes to the contact who belongs to the organization',
    async () => {
      fakeApi()
      server.use(
        http.get('/interactions/', ({ response }) =>
          response(200).json(page([interaction({ contact_ids: ['outsider', 'contact-1'] })])),
        ),
        http.get('/contacts/{contact_id}', ({ params, response }) =>
          response(200).json(
            contact({
              id: params.contact_id,
              organization_id: params.contact_id === 'contact-1' ? 'org-1' : 'org-2',
            }),
          ),
        ),
      )
      renderPage('?tab=interactions')
      await loaded()
      await waitFor(
        () =>
          expect(screen.getByRole('link', { name: 'Follow up' }).getAttribute('href')).toContain('contactId=contact-1'),
        wait,
      )
    },
    TIMEOUT,
  )

  test(
    'Follow up waits for the contact lookups',
    async () => {
      fakeApi()
      let answer = () => {}
      const held = new Promise<void>((resolve) => (answer = resolve))
      server.use(
        http.get('/interactions/', ({ response }) =>
          response(200).json(page([interaction({ contact_ids: ['outsider', 'contact-1'] })])),
        ),
        http.get('/contacts/{contact_id}', async ({ params, response }) => {
          if (params.contact_id === 'contact-1') await held
          return response(200).json(
            contact({ id: params.contact_id, organization_id: params.contact_id === 'contact-1' ? 'org-1' : 'org-2' }),
          )
        }),
      )
      renderPage('?tab=interactions')
      await loaded()
      expect(await screen.findByRole('button', { name: 'Follow up' }, wait)).toBeDisabled()
      expect(screen.queryByRole('link', { name: 'Follow up' })).not.toBeInTheDocument()
      answer()
      expect((await screen.findByRole('link', { name: 'Follow up' }, wait)).getAttribute('href')).toContain(
        'contactId=contact-1',
      )
    },
    TIMEOUT,
  )

  test.each([
    ['tasks', '/tasks/{task_id}', 'checkbox', 'Mark “Send the offer” as done', 'Could not update the task'],
    ['interactions', '/interactions/{interaction_id}', 'button', 'Mark happened', 'Could not update the interaction'],
  ] as const)(
    'a failed save on the %s tab is still said after a tab switch',
    async (list, path, role, control, message) => {
      fakeApi()
      let fail = () => {}
      const held = new Promise<void>((resolve) => (fail = resolve))
      let sent = false
      server.use(
        http.patch(path, async ({ response }) => {
          sent = true
          await held
          return response.untyped(HttpResponse.json({ detail: 'Nope' }, { status: 500 }))
        }),
      )
      const { queryClient } = renderPage(`?tab=${list}`)
      await loaded()
      await userEvent.click(await screen.findByRole(role, { name: control }, wait))
      await waitFor(() => expect(sent).toBe(true), wait)
      await openTab('Deals')
      fail()
      await waitFor(() => expect(queryClient.isMutating()).toBe(0), wait)
      await openTab(list === 'tasks' ? 'Tasks' : 'Interactions')
      expect(await screen.findByText(new RegExp(message), undefined, wait)).toBeInTheDocument()
    },
    TIMEOUT,
  )

  test(
    'an organization with nothing linked says so on each tab',
    async () => {
      fakeApi()
      server.use(
        http.get('/deals/', ({ response }) => response(200).json(page([]))),
        http.get('/tasks/', ({ response }) => response(200).json(page([]))),
        http.get('/interactions/', ({ response }) => response(200).json(page([]))),
      )
      renderPage('?tab=deals')
      await loaded()
      expect(await screen.findByText('No deals with this organization.', undefined, wait)).toBeInTheDocument()
      await countsOn('Deals', 0)
      await openTab('Tasks')
      expect(await screen.findByText('Nothing outstanding.', undefined, wait)).toBeInTheDocument()
      await openTab('Interactions')
      expect(await screen.findByText('Nothing logged yet.', undefined, wait)).toBeInTheDocument()
    },
    TIMEOUT,
  )
})
