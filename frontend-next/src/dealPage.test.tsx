import { QueryClientProvider } from '@tanstack/react-query'
import { createMemoryHistory, createRouter, RouterProvider } from '@tanstack/react-router'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { delay, HttpResponse } from 'msw'
import type { ReactNode } from 'react'
import { describe, expect, test, vi } from 'vitest'
import type { DealRead, TaskRead } from './api/types'
import { routeTree } from './routeTree.gen'
import { contact, deal, interaction, letter, me, note, task } from './test/fixtures'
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

const project = {
  id: 'project-1',
  name: 'Migration project',
  description: null,
  start_date: '2026-10-01',
  end_date: null,
  deal_id: 'deal-1',
  contact_ids: [],
  task_ids: [],
  document_ids: [],
  created_at: '2026-09-01T08:00:00Z',
  updated_at: '2026-09-01T08:00:00Z',
  version: 1,
}

const page = <T,>(items: T[]) => ({ items, total: items.length, skip: 0, limit: 50 })

// The deal and everything linked to it. Returns how often each linked list was
// asked for; a test overrides single handlers with a later server.use().
function fakeApi(d: DealRead, { tasks = [task()] }: { tasks?: TaskRead[] } = {}) {
  const requests = { tasks: 0, interactions: 0, documents: 0, letters: 0, projects: 0, notes: 0 }
  server.use(
    http.get('/users/me', ({ response }) => response(200).json(me())),
    http.get('/deals/{deal_id}', ({ response }) => response(200).json(d)),
    http.get('/tasks/', ({ response }) => {
      requests.tasks++
      return response(200).json(page(tasks))
    }),
    http.get('/interactions/', ({ response }) => {
      requests.interactions++
      return response(200).json(page([interaction()]))
    }),
    http.get('/documents/', ({ response }) => {
      requests.documents++
      return response(200).json(page([]))
    }),
    http.get('/letters/', ({ response }) => {
      requests.letters++
      return response(200).json(page([letter()]))
    }),
    http.get('/projects/', ({ response }) => {
      requests.projects++
      return response(200).json(page([project]))
    }),
    http.get('/notes/', ({ response }) => {
      requests.notes++
      return response(200).json(page([note({ deal_id: 'deal-1', deal_title: 'Platform migration' })]))
    }),
    http.get('/sequences/enrollments', ({ response }) => response(200).json(page([]))),
    http.get('/sequences/templates', ({ response }) => response(200).json(page([]))),
  )
  return requests
}

function renderDealPage(search = '', id = 'deal-1') {
  const { queryClient } = withQueryClient()
  const router = createRouter({
    routeTree,
    history: createMemoryHistory({ initialEntries: [`/deals/${id}${search}`] }),
    context: { api: testApi(), config: { apiUrl: 'http://api.test' }, queryClient } as never,
  })
  render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  )
  return router
}

const loaded = () => screen.findByRole('heading', { level: 1, name: 'Platform migration' }, wait)
const tab = (name: string) => screen.getByRole('tab', { name: new RegExp(`^${name}`) })
const openTab = (name: string) => userEvent.click(tab(name))
// The count arrives with the list, so waiting for it is waiting for the list.
const countsOn = (name: string, count: number) =>
  waitFor(() => expect(tab(name)).toHaveTextContent(`${name}${count}`), wait)

describe('deal page', () => {
  vi.stubGlobal('matchMedia', () => ({
    matches: false,
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
  }))
  // jsdom lacks both: useSelectedTabInView calls one, the router the other.
  vi.stubGlobal('scrollTo', () => undefined)
  HTMLElement.prototype.scrollIntoView = () => undefined

  test(
    'the header and all six counts show without opening a tab',
    async () => {
      fakeApi(deal({ stage: 'won', is_open: false, is_won: true, organization_id: 'org-1', organization_name: 'ACME' }))
      renderDealPage()
      await loaded()
      expect(screen.getByText('Won', { selector: '.badge' })).toBeInTheDocument()
      expect(screen.getByRole('link', { name: 'ACME' })).toHaveAttribute('href', '/organizations/org-1')
      expect(screen.getByRole('button', { name: 'Archive' })).toBeInTheDocument()
      expect(screen.getByRole('link', { name: 'Edit' })).toBeInTheDocument()
      expect(screen.getByRole('link', { name: 'Start project' })).toBeInTheDocument()
      await countsOn('Tasks', 1)
      await countsOn('Interactions', 1)
      await countsOn('Documents', 0)
      await countsOn('Letters', 1)
      await countsOn('Projects', 1)
      await countsOn('Notes', 1)
      await openTab('Notes')
      expect(screen.getByRole('link', { name: 'Met at the meetup' })).toHaveAttribute('href', '/notes/note-1')
      expect(screen.getByRole('button', { name: 'Add note' })).toBeInTheDocument()
    },
    TIMEOUT,
  )

  test(
    'pages through more notes than one page holds',
    async () => {
      fakeApi(deal())
      server.use(
        http.get('/notes/', ({ request, response }) => {
          const skip = Number(new URL(request.url).searchParams.get('skip') ?? 0)
          const title = skip ? 'The oldest one' : 'The newest one'
          return response(200).json({ items: [note({ id: `n-${skip}`, body: title, title })], total: 26, skip, limit: 25 })
        }),
      )
      renderDealPage()
      await loaded()
      await countsOn('Notes', 26)
      await openTab('Notes')
      await userEvent.click(screen.getByRole('button', { name: /Next/ }))
      expect(await screen.findByRole('link', { name: 'The oldest one' }, wait)).toBeInTheDocument()
    },
    TIMEOUT,
  )

  test(
    'each linked list is requested once, also after switching tabs',
    async () => {
      const d = deal()
      const requests = fakeApi(d)
      // The lists are in the cache before any section mounts.
      server.use(
        http.get('/deals/{deal_id}', async ({ response }) => {
          await delay(200)
          return response(200).json(d)
        }),
      )
      renderDealPage()
      await loaded()
      for (const name of ['Letters', 'Projects', 'Notes', 'Documents', 'Interactions', 'Tasks']) {
        await openTab(name)
        expect(tab(name)).toHaveAttribute('aria-selected', 'true')
      }
      await openTab('Letters')
      await screen.findByRole('link', { name: 'Zweiter Blick' })
      // Time for a refetch to reach the fake.
      await delay(100)
      expect(requests).toEqual({ tasks: 1, interactions: 1, documents: 1, letters: 1, projects: 1, notes: 1 })
    },
    TIMEOUT,
  )

  test(
    'each tab shows its rows or its empty text and is kept in the URL',
    async () => {
      fakeApi(deal())
      const router = renderDealPage()
      await loaded()
      expect(await screen.findByRole('link', { name: 'Send the offer' }, wait)).toBeInTheDocument()
      expect(screen.getByRole('link', { name: 'Add task' })).toBeInTheDocument()

      await openTab('Interactions')
      expect(await screen.findByRole('link', { name: 'Kick-off call' })).toBeInTheDocument()
      expect(screen.getByRole('link', { name: 'Log interaction' })).toBeInTheDocument()
      expect(router.state.location.search).toEqual({ tab: 'interactions' })

      await openTab('Documents')
      expect(await screen.findByText('Nothing filed here yet.')).toBeInTheDocument()
      expect(screen.getByRole('link', { name: 'Upload document' })).toBeInTheDocument()
      expect(router.state.location.search).toEqual({ tab: 'documents' })

      await openTab('Letters')
      expect(await screen.findByRole('link', { name: 'Zweiter Blick' })).toBeInTheDocument()
      expect(screen.getByText('Draft', { selector: '.badge' })).toBeInTheDocument()
      expect(router.state.location.search).toEqual({ tab: 'letters' })

      await openTab('Projects')
      expect(await screen.findByRole('link', { name: 'Migration project' })).toBeInTheDocument()
      expect(router.state.location.search).toEqual({ tab: 'projects' })

      await openTab('Tasks')
      expect(router.state.location.search).toEqual({})
    },
    TIMEOUT,
  )

  test(
    'a link with ?tab=letters starts on the letters',
    async () => {
      fakeApi(deal())
      renderDealPage('?tab=letters')
      await loaded()
      expect(tab('Letters')).toHaveAttribute('aria-selected', 'true')
      expect(await screen.findByRole('link', { name: 'Zweiter Blick' }, wait)).toBeInTheDocument()
    },
    TIMEOUT,
  )

  test(
    '"Show done" asks for done tasks, updates the count and survives a tab switch',
    async () => {
      fakeApi(deal())
      const asked: (string | null)[] = []
      server.use(
        http.get('/tasks/', ({ request, response }) => {
          const all = new URL(request.url).searchParams.get('include_done')
          asked.push(all)
          return response(200).json(page(all ? [task(), task({ id: 'task-2', title: 'Old', done: true })] : []))
        }),
      )
      renderDealPage()
      await loaded()
      expect(await screen.findByText('Nothing outstanding.', undefined, wait)).toBeInTheDocument()
      await countsOn('Tasks', 0)

      await userEvent.click(screen.getByRole('checkbox', { name: 'Show done' }))
      await countsOn('Tasks', 2)
      expect(asked).toContain('true')

      await openTab('Documents')
      await countsOn('Tasks', 2)
      await openTab('Tasks')
      expect(screen.getByRole('checkbox', { name: 'Show done' })).toBeChecked()
      expect(screen.getByRole('link', { name: 'Old' })).toBeInTheDocument()
    },
    TIMEOUT,
  )

  test(
    'ticking off a repeating task says when it is due again',
    async () => {
      fakeApi(deal())
      const sent: unknown[] = []
      server.use(
        http.patch('/tasks/{task_id}', async ({ request, response }) => {
          sent.push(await request.clone().json())
          return response(200).json({
            ...task({ done: true }),
            next_occurrence: task({ id: 'task-2', due_date: '2026-12-02T12:00:00Z' }),
          })
        }),
      )
      let done = false
      server.use(http.get('/tasks/', ({ response }) => response(200).json(page([task({ done })]))))
      renderDealPage()
      await loaded()
      const box = await screen.findByRole('checkbox', { name: 'Mark “Send the offer” as done' }, wait)
      done = true
      await userEvent.click(box)
      expect(await screen.findByRole('status', undefined, wait)).toHaveTextContent(
        /Repeated: “Send the offer” is due again .*2026/,
      )
      // The list is read again and shows the new state.
      expect(await screen.findByRole('checkbox', { name: 'Mark “Send the offer” as not done' }, wait)).toBeChecked()
      expect(sent).toEqual([{ done: true }])
    },
    TIMEOUT,
  )

  test(
    'marking an interaction as happened saves it',
    async () => {
      fakeApi(deal())
      const sent: unknown[] = []
      server.use(
        http.patch('/interactions/{interaction_id}', async ({ request, response }) => {
          sent.push(await request.clone().json())
          return response(200).json(interaction({ done: true }))
        }),
      )
      let done = false
      server.use(http.get('/interactions/', ({ response }) => response(200).json(page([interaction({ done })]))))
      renderDealPage('?tab=interactions')
      await loaded()
      const button = await screen.findByRole('button', { name: 'Mark happened' }, wait)
      done = true
      await userEvent.click(button)
      // The list is read again, and a happened one has no button.
      await waitFor(() => expect(button).not.toBeInTheDocument(), wait)
      expect(sent).toEqual([{ done: true }])
    },
    TIMEOUT,
  )

  test(
    '"New letter" creates one and opens its page',
    async () => {
      fakeApi(deal())
      const sent: unknown[] = []
      server.use(
        http.post('/letters/', async ({ request, response }) => {
          sent.push(await request.clone().json())
          return response(201).json(letter({ id: 'new' }))
        }),
        http.get('/letters/{letter_id}', ({ response }) => response(200).json(letter({ id: 'new' }))),
      )
      const router = renderDealPage('?tab=letters')
      await loaded()
      await userEvent.click(screen.getByRole('button', { name: 'New letter' }))
      await waitFor(() => expect(router.state.location.pathname).toBe('/deals/deal-1/letters/new'), wait)
      expect(sent).toEqual([{ deal_id: 'deal-1' }])
      await screen.findByRole('textbox', { name: 'Subject' }, wait)
    },
    TIMEOUT,
  )

  // A tab's content unmounts when another is chosen; a write still running
  // must keep its control disabled on return.
  // A write that never answers; `count` is called for each one sent.
  const stuck = async (count: () => void) => {
    count()
    await delay('infinite')
    return HttpResponse.json({})
  }

  test.each([
    ['letters', (count: () => void) => http.post('/letters/', async ({ response }) => response.untyped(await stuck(count))), () => screen.getByRole('button', { name: /New letter|Creating…/ })],
    ['tasks', (count: () => void) => http.patch('/tasks/{task_id}', async ({ response }) => response.untyped(await stuck(count))), () => screen.getByRole('checkbox', { name: /Send the offer/ })],
    ['interactions', (count: () => void) => http.patch('/interactions/{interaction_id}', async ({ response }) => response.untyped(await stuck(count))), () => screen.getByRole('button', { name: 'Mark happened' })],
  ] as const)(
    'a write on the %s tab is not offered again after a tab switch',
    async (name, handler, control) => {
      fakeApi(deal())
      let writes = 0
      server.use(handler(() => writes++))
      renderDealPage(`?tab=${name}`)
      await loaded()
      const label = name[0].toUpperCase() + name.slice(1)
      await countsOn(label, 1)
      await userEvent.click(control())
      await waitFor(() => expect(control()).toBeDisabled(), wait)

      await openTab('Documents')
      await openTab(label)
      expect(control()).toBeDisabled()
      await userEvent.click(control())
      expect(writes).toBe(1)
    },
    TIMEOUT,
  )

  test(
    'a deal id typed in upper case still loads each list once',
    async () => {
      const requests = fakeApi(deal())
      renderDealPage('', 'DEAL-1')
      await loaded()
      await countsOn('Tasks', 1)
      await openTab('Letters')
      await screen.findByRole('link', { name: 'Zweiter Blick' })
      // Time for a second request to reach the fake.
      await delay(100)
      expect(requests).toEqual({ tasks: 1, interactions: 1, documents: 1, letters: 1, projects: 1, notes: 1 })
    },
    TIMEOUT,
  )

  test(
    'a refused new letter shows why',
    async () => {
      fakeApi(deal())
      server.use(
        http.post('/letters/', ({ response }) =>
          response.untyped(HttpResponse.json({ detail: 'This deal is closed' }, { status: 409 })),
        ),
      )
      renderDealPage('?tab=letters')
      await loaded()
      await userEvent.click(screen.getByRole('button', { name: 'New letter' }))
      expect(await screen.findByRole('alert', undefined, wait)).toHaveTextContent('This deal is closed')
    },
    TIMEOUT,
  )

  test(
    'a letter refused while another tab was open says why, once',
    async () => {
      fakeApi(deal())
      let refuse = () => {}
      const refused = new Promise<void>((resolve) => (refuse = resolve))
      server.use(
        http.post('/letters/', async ({ response }) => {
          await refused
          return response.untyped(HttpResponse.json({ detail: 'This deal is closed' }, { status: 409 }))
        }),
      )
      renderDealPage('?tab=letters')
      await loaded()
      await userEvent.click(screen.getByRole('button', { name: 'New letter' }))
      await openTab('Tasks')
      await openTab('Letters')
      expect(screen.getByRole('button', { name: 'Creating…' })).toBeDisabled()
      refuse()
      expect(await screen.findByRole('alert', undefined, wait)).toHaveTextContent('This deal is closed')

      await openTab('Tasks')
      await openTab('Letters')
      expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    },
    TIMEOUT,
  )

  test.each([
    ['an archived', { archived_at: '2026-09-03T08:00:00Z' }],
    ['a closed', { stage: 'lost', is_open: false }],
  ] as const)(
    '%s deal offers no new letter',
    async (_, overrides) => {
      fakeApi(deal(overrides))
      renderDealPage('?tab=letters')
      await loaded()
      await screen.findByRole('link', { name: 'Zweiter Blick' }, wait)
      expect(screen.queryByRole('button', { name: 'New letter' })).not.toBeInTheDocument()
    },
    TIMEOUT,
  )

  async function chooseLost() {
    await userEvent.click(screen.getByRole('button', { name: /Stage/ }))
    await userEvent.click(await screen.findByRole('option', { name: 'Lost' }))
    return screen.findByRole('dialog', { name: 'Mark as lost' })
  }

  test(
    'moving to Lost asks why and posts the move',
    async () => {
      fakeApi(deal())
      const sent: unknown[] = []
      server.use(
        http.post('/deals/{deal_id}/stage', async ({ request, response }) => {
          sent.push(await request.clone().json())
          return response(200).json(deal({ stage: 'lost' }))
        }),
      )
      renderDealPage()
      await loaded()
      const dialog = await chooseLost()
      expect(sent).toHaveLength(0)
      await userEvent.click(within(dialog).getByRole('button', { name: 'Mark as lost' }))
      await waitFor(() => expect(sent).toHaveLength(1), wait)
      expect(sent[0]).toMatchObject({ stage: 'lost' })
    },
    TIMEOUT,
  )

  // Records what the stage endpoint is sent.
  function recordMoves() {
    const sent: unknown[] = []
    server.use(
      http.post('/deals/{deal_id}/stage', async ({ request, response }) => {
        sent.push(await request.clone().json())
        return response(200).json(deal())
      }),
    )
    return sent
  }

  async function chooseWon() {
    await userEvent.click(screen.getByRole('button', { name: /Stage/ }))
    await userEvent.click(await screen.findByRole('option', { name: 'Won' }))
  }

  const twoTasks = [task(), task({ id: 'task-2', title: 'Follow up on offer' })]

  test(
    'winning offers the open tasks, checked, and sends the ones left checked',
    async () => {
      fakeApi(deal(), { tasks: twoTasks })
      const sent = recordMoves()
      renderDealPage()
      await loaded()
      await chooseWon()
      const dialog = await screen.findByRole('dialog', { name: 'Mark as won' }, wait)
      const first = within(dialog).getByRole('checkbox', { name: /Send the offer/ })
      expect(first).toBeChecked()
      expect(within(dialog).getByRole('checkbox', { name: /Follow up on offer/ })).toBeChecked()

      await userEvent.click(first)
      await userEvent.click(within(dialog).getByRole('button', { name: 'Mark as won' }))

      await waitFor(() => expect(sent).toHaveLength(1), wait)
      expect(sent[0]).toEqual({ stage: 'won', lost_reason: null, complete_task_ids: ['task-2'] })
    },
    TIMEOUT,
  )

  test(
    'losing offers the open tasks, unchecked, and sends the checked ones',
    async () => {
      fakeApi(deal(), { tasks: twoTasks })
      const sent = recordMoves()
      renderDealPage()
      await loaded()
      const dialog = await chooseLost()
      const second = await within(dialog).findByRole('checkbox', { name: /Follow up on offer/ }, wait)
      expect(second).not.toBeChecked()
      expect(within(dialog).getByRole('checkbox', { name: /Send the offer/ })).not.toBeChecked()

      await userEvent.click(second)
      await userEvent.click(within(dialog).getByRole('button', { name: 'Mark as lost' }))

      await waitFor(() => expect(sent).toHaveLength(1), wait)
      expect(sent[0]).toMatchObject({ stage: 'lost', complete_task_ids: ['task-2'] })
    },
    TIMEOUT,
  )

  test(
    'without open tasks a win goes straight through',
    async () => {
      fakeApi(deal(), { tasks: [] })
      const sent = recordMoves()
      renderDealPage()
      await loaded()
      await chooseWon()

      await waitFor(() => expect(sent).toEqual([{ stage: 'won', lost_reason: null }]), wait)
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    },
    TIMEOUT,
  )

  test(
    'without open tasks the lost dialog has no task list',
    async () => {
      const requests = fakeApi(deal(), { tasks: [] })
      renderDealPage()
      await loaded()
      const before = requests.tasks
      const dialog = await chooseLost()
      await waitFor(() => expect(requests.tasks).toBeGreaterThan(before), wait)
      expect(within(dialog).queryByRole('group', { name: 'Complete open tasks' })).not.toBeInTheDocument()
    },
    TIMEOUT,
  )

  test(
    'a failed move is said on the page',
    async () => {
      fakeApi(deal())
      server.use(
        http.post('/deals/{deal_id}/stage', ({ response }) =>
          response.untyped(HttpResponse.json({ detail: 'Nope' }, { status: 409 })),
        ),
      )
      renderDealPage()
      await loaded()
      const dialog = await chooseLost()
      await userEvent.click(within(dialog).getByRole('button', { name: 'Mark as lost' }))
      expect(await screen.findByRole('alert', undefined, wait)).toHaveTextContent('Could not move the deal: Nope')
    },
    TIMEOUT,
  )

  test(
    'an archived deal has the notice, no header actions and no stage select',
    async () => {
      fakeApi(deal({ archived_at: '2026-09-03T08:00:00Z' }))
      renderDealPage()
      await loaded()
      expect(screen.getByRole('status')).toHaveTextContent('This deal is hidden from lists and search')
      expect(screen.getByRole('button', { name: 'Restore' })).toBeInTheDocument()
      expect(screen.queryByRole('button', { name: 'Archive' })).not.toBeInTheDocument()
      expect(screen.queryByRole('link', { name: 'Edit' })).not.toBeInTheDocument()
      expect(screen.queryByRole('button', { name: /Stage/ })).not.toBeInTheDocument()
    },
    TIMEOUT,
  )

  test(
    'a tender shows its tender facts',
    async () => {
      fakeApi(deal({ deal_kind: 'tender' }))
      renderDealPage()
      await loaded()
      expect(screen.getByRole('heading', { name: 'Public tender' })).toBeInTheDocument()
    },
    TIMEOUT,
  )

  test(
    'an unknown deal says so',
    async () => {
      fakeApi(deal())
      server.use(
        http.get('/deals/{deal_id}', ({ response }) =>
          response.untyped(HttpResponse.json({ detail: 'Not found' }, { status: 404 })),
        ),
      )
      renderDealPage()
      expect(await screen.findByText('This deal does not exist, or was deleted.', undefined, wait)).toBeInTheDocument()
      expect(screen.getByRole('link', { name: '← Deals' })).toBeInTheDocument()
    },
    TIMEOUT,
  )

  const linked = { contact_id: 'contact-1', contact_name: 'Maria Huber', organization_id: 'org-1', organization_name: 'ACME' }

  const hrefParams = async (name: string) => {
    const link = await screen.findByRole('link', { name }, wait)
    const url = new URL(link.getAttribute('href') ?? '', 'http://app.test')
    return { path: url.pathname, ...Object.fromEntries(url.searchParams) }
  }

  test(
    'what is started on a deal carries its contact and organization',
    async () => {
      fakeApi(deal(linked))
      renderDealPage('?tab=interactions')
      await loaded()
      const links = { dealId: 'deal-1', contactId: 'contact-1', organizationId: 'org-1' }
      expect(await hrefParams('Log call')).toEqual({ path: '/interactions/new', ...links, log: 'call' })
      expect(await hrefParams('Log interaction')).toEqual({ path: '/interactions/new', ...links })
      expect(await hrefParams('Follow up')).toEqual({
        path: '/tasks/new',
        interactionId: 'interaction-1',
        interactionSubject: 'Kick-off call',
        contactId: 'contact-1',
        contactName: 'Maria Huber',
        dealId: 'deal-1',
        dealTitle: 'Platform migration',
      })
      await openTab('Tasks')
      expect(await hrefParams('Add task')).toEqual({
        path: '/tasks/new',
        dealId: 'deal-1',
        dealTitle: 'Platform migration',
        contactId: 'contact-1',
        contactName: 'Maria Huber',
      })
    },
    TIMEOUT,
  )

  test(
    'a deal without contact or organization links only itself',
    async () => {
      fakeApi(deal())
      renderDealPage('?tab=interactions')
      await loaded()
      expect(await hrefParams('Log call')).toEqual({ path: '/interactions/new', dealId: 'deal-1', log: 'call' })
      expect(await hrefParams('Log interaction')).toEqual({ path: '/interactions/new', dealId: 'deal-1' })
      expect(await hrefParams('Follow up')).toEqual({
        path: '/tasks/new',
        interactionId: 'interaction-1',
        interactionSubject: 'Kick-off call',
        dealId: 'deal-1',
        dealTitle: 'Platform migration',
      })
      await openTab('Tasks')
      expect(await hrefParams('Add task')).toEqual({ path: '/tasks/new', dealId: 'deal-1', dealTitle: 'Platform migration' })
    },
    TIMEOUT,
  )

  test(
    "a follow-up keeps the interaction's own contact",
    async () => {
      fakeApi(deal(linked))
      server.use(
        http.get('/interactions/', ({ response }) => response(200).json(page([interaction({ contact_ids: ['contact-2'] })]))),
        http.get('/contacts/{contact_id}', ({ response }) => response(200).json(contact({ id: 'contact-2', name: 'Ada' }))),
      )
      renderDealPage('?tab=interactions')
      await loaded()
      const params = await hrefParams('Follow up')
      expect(params).toMatchObject({ contactId: 'contact-2', dealId: 'deal-1' })
      expect(params).not.toHaveProperty('contactName')
    },
    TIMEOUT,
  )

  // The names the form looks up for the ids it was opened with.
  const lookups = () =>
    server.use(
      http.get('/contacts/{contact_id}', ({ response }) => response(200).json(contact())),
      http.get('/organizations/{organization_id}', ({ response }) => response(200).json({ id: 'org-1', name: 'ACME', first_contact_basis: 'postal_or_in_person_only', do_not_contact: false, retention_keep: false, contact_count: 0, created_at: '2026-09-01T08:00:00Z', updated_at: '2026-09-01T08:00:00Z', version: 1 })),
    )

  test(
    '"Log call" opens a call linked to all three',
    async () => {
      fakeApi(deal(linked))
      lookups()
      const sent: unknown[] = []
      server.use(
        http.post('/interactions/', async ({ request, response }) => {
          sent.push(await request.clone().json())
          return response(201).json(interaction({ kind: 'call' }))
        }),
      )
      renderDealPage('?tab=interactions')
      await loaded()
      await userEvent.click(await screen.findByRole('link', { name: 'Log call' }, wait))
      expect(await screen.findByRole('heading', { level: 1, name: 'Log call' }, wait)).toBeInTheDocument()
      for (const name of ['Maria Huber', 'ACME', 'Platform migration']) {
        expect(await screen.findByRole('button', { name: `Unlink ${name}` }, wait)).toBeInTheDocument()
      }
      await userEvent.type(screen.getByRole('textbox', { name: 'Subject' }), 'Budget')
      await userEvent.click(screen.getByRole('button', { name: 'Save' }))
      await waitFor(() => expect(sent).toHaveLength(1), wait)
      expect(sent[0]).toMatchObject({
        kind: 'call',
        contact_ids: ['contact-1'],
        organization_ids: ['org-1'],
        deal_ids: ['deal-1'],
      })
    },
    TIMEOUT,
  )

  test(
    '"Add task" opens the task form with the contact and the deal',
    async () => {
      fakeApi(deal(linked))
      lookups()
      const sent: unknown[] = []
      server.use(
        http.post('/tasks/', async ({ request, response }) => {
          sent.push(await request.clone().json())
          return response(201).json(task())
        }),
      )
      renderDealPage()
      await loaded()
      await userEvent.click(await screen.findByRole('link', { name: 'Add task' }, wait))
      const title = await screen.findByRole('textbox', { name: 'Title' }, wait)
      expect(screen.getByRole('combobox', { name: 'Contact' })).toHaveValue('Maria Huber')
      expect(screen.getByDisplayValue('Platform migration')).toBeInTheDocument()
      await userEvent.type(title, 'Send slides')
      await userEvent.click(screen.getByRole('button', { name: /Add task|Create task|Save/ }))
      await waitFor(() => expect(sent).toHaveLength(1), wait)
      expect(sent[0]).toMatchObject({ contact_id: 'contact-1', deal_id: 'deal-1' })
    },
    TIMEOUT,
  )

  test(
    'a note added on a deal is filed under all three, the list stays the deal\'s',
    async () => {
      fakeApi(deal(linked))
      const asked: string[] = []
      const sent: unknown[] = []
      server.use(
        http.get('/notes/', ({ request, response }) => {
          asked.push(new URL(request.url).search)
          return response(200).json(page([]))
        }),
        http.post('/notes/', async ({ request, response }) => {
          sent.push(await request.clone().json())
          return response(201).json(note())
        }),
      )
      renderDealPage('?tab=notes')
      await loaded()
      await userEvent.click(await screen.findByRole('button', { name: 'Add note' }, wait))
      const dialog = await screen.findByRole('dialog')
      expect(within(dialog).getByText('Platform migration, Maria Huber, ACME')).toBeInTheDocument()
      await userEvent.type(within(dialog).getByRole('textbox', { name: 'Note' }), 'Call them')
      await userEvent.click(within(dialog).getByRole('button', { name: 'Save' }))
      await waitFor(
        () => expect(sent).toEqual([{ body: 'Call them', contact_id: 'contact-1', organization_id: 'org-1', deal_id: 'deal-1' }]),
        wait,
      )
      expect(asked.length).toBeGreaterThan(0)
      for (const search of asked) {
        expect(search).toContain('deal_id=deal-1')
        expect(search).not.toMatch(/contact_id|organization_id/)
      }
    },
    TIMEOUT,
  )
})
