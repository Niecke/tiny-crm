import { QueryClientProvider } from '@tanstack/react-query'
import { createMemoryHistory, createRouter, RouterProvider } from '@tanstack/react-router'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { HttpResponse } from 'msw'
import type { ReactNode } from 'react'
import { beforeEach, describe, expect, test, vi } from 'vitest'
import type { ContactRead, DocumentRead, InteractionRead, TaskRead } from './api/types'
import { routeTree } from './routeTree.gen'
import { contact, deal, me } from './test/fixtures'
import { withQueryClient } from './test/query'
import { http, server, testApi } from './test/server'

vi.mock('./components/AppShell', () => ({ AppShell: ({ children }: { children: ReactNode }) => <>{children}</> }))
vi.mock('./theme', async (importOriginal) => ({ ...(await importOriginal<object>()), useAppliedTheme: () => undefined }))
vi.mock('./token', async (importOriginal) => ({ ...(await importOriginal<object>()), getToken: () => 'token' }))
vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener: () => undefined, removeEventListener: () => undefined }))

// jsdom has no layout, so no scrolling either; the tab strip asks for it.
beforeEach(() => {
  window.HTMLElement.prototype.scrollIntoView = vi.fn()
})

const task: TaskRead = {
  id: 'task-1',
  title: 'Call back',
  priority: 2,
  tags: [],
  done: false,
  recurrence_rule: 'weekly',
  recurrence_interval: 1,
  due_date: '2026-12-01T12:00:00Z',
  contact_id: 'contact-1',
  contact_name: 'Maria Huber',
  project_ids: [],
  created: '2026-11-01T08:00:00Z',
  updated: '2026-11-01T08:00:00Z',
  version: 1,
}

const interaction: InteractionRead = {
  id: 'interaction-1',
  kind: 'meeting',
  direction: 'outbound',
  subject: 'Kickoff meeting',
  notes: null,
  occurred_at: '2026-11-02T10:00:00Z',
  duration_minutes: null,
  done: false,
  tags: [],
  contact_ids: ['contact-1'],
  organization_ids: [],
  deal_ids: [],
  project_ids: [],
  created_at: '2026-11-01T08:00:00Z',
  updated_at: '2026-11-01T08:00:00Z',
  version: 1,
}

const document: DocumentRead = {
  id: 'document-1',
  title: 'Framework agreement',
  description: null,
  tags: [],
  format: 'pdf',
  size: 1024,
  storage_key: 'documents/document-1',
  contact_ids: ['contact-1'],
  organization_ids: [],
  deal_ids: [],
  project_ids: [],
  created_at: '2026-11-01T08:00:00Z',
  updated_at: '2026-11-01T08:00:00Z',
  version: 1,
  has_preview: false,
}

const page = <T,>(items: T[]) => ({ items, total: items.length, skip: 0, limit: 50 })

function open({
  url = '/contacts/contact-1',
  record = contact(),
  organizationDoNotContact = false,
}: { url?: string; record?: ContactRead; organizationDoNotContact?: boolean } = {}) {
  const calls: string[] = []
  let current = record
  server.use(
    http.get('/users/me', ({ response }) => response(200).json(me())),
    http.get('/contacts/{contact_id}', ({ response }) => response(200).json(current)),
    http.get('/organizations/{organization_id}', ({ response }) =>
      response(200).json({
        id: 'org-1',
        name: 'ACME',
        first_contact_basis: 'postal_or_in_person_only',
        do_not_contact: organizationDoNotContact,
        retention_keep: false,
        contact_count: 1,
        created_at: '2026-09-01T08:00:00Z',
        updated_at: '2026-09-01T08:00:00Z',
        version: 1,
      }),
    ),
    http.get('/contacts/{contact_id}/timeline', ({ response }) =>
      response(200).json(
        page([
          {
            id: task.id,
            item_type: 'task' as const,
            timestamp: '2026-11-03T10:00:00Z',
            title: task.title,
            metadata: { done: false },
          },
        ]),
      ),
    ),
    http.get('/contacts/{contact_id}/retention', ({ response }) =>
      response(200).json({ status: 'kept', reasons: ['keep_flag'], last_contact_on: '2026-11-02', due_on: '2028-11-02' }),
    ),
    http.get('/contacts/{contact_id}/vcard', ({ response }) =>
      response.untyped(HttpResponse.json({ detail: 'The vCard could not be built.' }, { status: 500 })),
    ),
    http.post('/contacts/{contact_id}/archive', ({ response }) => {
      current = { ...current, archived_at: '2026-12-27T10:00:00Z' }
      return response(200).json(current)
    }),
    http.get('/tasks/', ({ response }) => response(200).json(page([task]))),
    http.get('/interactions/', ({ response }) => response(200).json(page([interaction]))),
    http.get('/deals/', ({ response }) => response(200).json(page([deal({ contact_id: 'contact-1' })]))),
    http.get('/documents/', ({ response }) => response(200).json(page([document]))),
    http.get('/profiles/', ({ response }) => response(200).json(page([]))),
    http.get('/research/runs/latest', ({ response }) => response(200).json(null)),
    http.patch('/tasks/{task_id}', async ({ params, request, response }) => {
      calls.push(`task ${params.task_id} ${JSON.stringify(await request.json())}`)
      return response(200).json({
        ...task,
        done: true,
        next_occurrence: { ...task, id: 'task-2', due_date: '2026-12-08T12:00:00Z' },
      })
    }),
    http.patch('/interactions/{interaction_id}', async ({ params, request, response }) => {
      calls.push(`interaction ${params.interaction_id} ${JSON.stringify(await request.json())}`)
      return response(200).json({ ...interaction, done: true })
    }),
  )
  const { queryClient } = withQueryClient()
  const router = createRouter({
    routeTree,
    history: createMemoryHistory({ initialEntries: [url] }),
    context: { api: testApi(), config: { apiUrl: 'http://api.test' }, queryClient } as never,
  })
  render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  )
  return { calls, router }
}

const slow = { timeout: 15000 }

const tab = (name: string) => screen.getByRole('tab', { name: new RegExp(`^${name}`) })

// Counts arrive with their own requests, after the contact.
async function loaded() {
  await screen.findByRole('heading', { level: 1, name: 'Maria Huber' }, slow)
  await waitFor(() => expect(tab('Documents')).toHaveTextContent('Documents1'), slow)
}

describe('contact page', () => {
  test('shows header, facts, notes and every tab count', async () => {
    open({
      record: contact({ job_title: 'CTO', email: 'maria@example.com', phone: '+43 1 234', notes: 'Met in Graz.' }),
    })
    await loaded()
    expect(screen.getByText('CTO')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: '+43 1 234' })).toBeInTheDocument()
    expect(screen.getByText('maria@example.com')).toBeInTheDocument()
    expect(await screen.findByText('Data retention')).toBeInTheDocument()
    expect(screen.getByText('Met in Graz.')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Edit' })).toBeInTheDocument()
    for (const name of ['Timeline', 'Tasks', 'Interactions', 'Deals', 'Documents']) {
      await waitFor(() => expect(tab(name)).toHaveTextContent(`${name}1`))
    }
  }, 20000)

  test('opens each tab, keeping the list filters in the URL', async () => {
    const { router } = open({ url: '/contacts/contact-1?q=mar' })
    await loaded()
    const records = [
      ['Tasks', 'Call back', 'tasks'],
      ['Interactions', 'Kickoff meeting', 'interactions'],
      ['Deals', 'Platform migration', 'deals'],
      ['Documents', 'Framework agreement', 'documents'],
      ['Timeline', 'Call back', undefined],
    ] as const
    for (const [name, record, param] of records) {
      await userEvent.click(tab(name))
      const panel = screen.getByRole('tabpanel')
      expect(await within(panel).findByRole('link', { name: record })).toBeInTheDocument()
      expect(router.state.location.search).toEqual(param ? { q: 'mar', tab: param } : { q: 'mar' })
    }
  }, 20000)

  test('keeps the timeline filter and "Show done" across a tab switch', async () => {
    open()
    await loaded()
    await userEvent.click(screen.getByRole('radio', { name: 'Tasks' }))
    await userEvent.click(tab('Tasks'))
    await userEvent.click(screen.getByRole('checkbox', { name: 'Show done' }))
    await userEvent.click(tab('Timeline'))
    expect(screen.getByRole('radio', { name: 'Tasks' })).toBeChecked()
    await userEvent.click(tab('Tasks'))
    expect(screen.getByRole('checkbox', { name: 'Show done' })).toBeChecked()
  }, 20000)

  test('says on the Tasks tab that a task ticked in the timeline repeated', async () => {
    const { calls } = open()
    await loaded()
    await userEvent.click(await screen.findByRole('checkbox', { name: 'Mark “Call back” as done' }))
    await waitFor(() => expect(calls).toEqual(['task task-1 {"done":true}']))
    await userEvent.click(tab('Tasks'))
    expect(await screen.findByText(/Repeated: “Call back” is due again/)).toBeInTheDocument()
  }, 20000)

  test('lists a note on the timeline and filters for notes', async () => {
    const asked: (string | null)[] = []
    open()
    server.use(
      http.get('/contacts/{contact_id}/timeline', ({ request, response }) => {
        asked.push(new URL(request.url).searchParams.get('types'))
        return response(200).json(
          page([
            {
              id: 'note-1',
              item_type: 'note' as const,
              timestamp: '2026-11-03T10:00:00Z',
              title: 'Met at the meetup',
              description: 'Wants a quote',
              metadata: {},
            },
          ]),
        )
      }),
    )
    await loaded()
    expect(await screen.findByRole('link', { name: 'Met at the meetup' }, slow)).toHaveAttribute('href', '/notes/note-1')
    expect(screen.getByText('Note', { selector: '.badge' })).toBeInTheDocument()
    expect(screen.getByText('Wants a quote')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('radio', { name: 'Notes' }))
    await waitFor(() => expect(asked).toContain('note'))
    expect(screen.getByRole('button', { name: 'Add note' })).toBeInTheDocument()
  }, 20000)

  test('does not carry a half-written note over to another contact', async () => {
    const { router } = open()
    server.use(
      http.get('/contacts/{contact_id}', ({ params, response }) =>
        response(200).json(contact({ id: params.contact_id })),
      ),
    )
    const addNote = async () => {
      await userEvent.click(await screen.findByRole('button', { name: 'Add note' }, slow))
      return screen.findByRole('textbox', { name: 'Note' }, slow)
    }
    const go = (contactId: string) => router.navigate({ to: '/contacts/$contactId', params: { contactId } })
    await loaded()
    // Both contacts cached, so the page stays mounted between them.
    await go('contact-2')
    await loaded()
    await go('contact-1')
    await loaded()
    await userEvent.type(await addNote(), 'About the first')
    await userEvent.click(screen.getByRole('button', { name: 'Done' }))
    await go('contact-2')

    expect(await addNote()).toHaveValue('')
  }, 30000)

  test('marks an interaction as happened', async () => {
    const { calls } = open({ url: '/contacts/contact-1?tab=interactions' })
    await loaded()
    await userEvent.click(await screen.findByRole('button', { name: 'Mark happened' }))
    await waitFor(() => expect(calls).toEqual(['interaction interaction-1 {"done":true}']))
  }, 20000)

  test('replaces the header actions with the notice after archiving', async () => {
    open()
    await loaded()
    await userEvent.click(screen.getByRole('button', { name: 'Archive' }))
    expect(await screen.findByRole('button', { name: 'Restore' })).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'Edit' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Export vCard' })).not.toBeInTheDocument()
  }, 20000)

  test('shows why a vCard export failed', async () => {
    open()
    await loaded()
    await userEvent.click(screen.getByRole('button', { name: 'Export vCard' }))
    expect(await screen.findByText('The vCard could not be built.')).toBeInTheDocument()
  }, 20000)

  test('says so for a contact that does not exist', async () => {
    server.use(
      http.get('/users/me', ({ response }) => response(200).json(me())),
      http.get('/contacts/{contact_id}', ({ response }) =>
        response.untyped(HttpResponse.json({ detail: 'Contact not found' }, { status: 404 })),
      ),
    )
    const { queryClient } = withQueryClient()
    const router = createRouter({
      routeTree,
      history: createMemoryHistory({ initialEntries: ['/contacts/gone'] }),
      context: { api: testApi(), config: { apiUrl: 'http://api.test' }, queryClient } as never,
    })
    render(
      <QueryClientProvider client={queryClient}>
        <RouterProvider router={router} />
      </QueryClientProvider>,
    )
    expect(await screen.findByText('This contact does not exist, or was deleted.', undefined, slow)).toBeInTheDocument()
  }, 20000)

  test('leads from a blocked email to the basis on the edit form', async () => {
    const { router } = open({ url: '/contacts/contact-1?q=mar', record: contact({ email: 'maria@example.com' }) })
    await loaded()
    await userEvent.click(screen.getByRole('button', { name: 'maria@example.com' }))
    await userEvent.click(await screen.findByRole('link', { name: 'Set the contact basis' }))
    const basis = await screen.findByRole('button', { name: /Basis/ }, slow)
    await waitFor(() => expect(basis).toHaveFocus())
    expect(router.state.location.pathname).toBe('/contacts/contact-1/edit')
    expect(router.state.location.search).toEqual({ q: 'mar' })
    expect(router.state.location.hash).toBe('first-contact')
  }, 20000)

  test.each([
    [false, 'No contact basis is recorded', 1],
    [true, 'The organization is marked “Do not contact”', 0],
  ])(
    'offers the basis link depending on the organization (do not contact: %s)',
    async (organizationDoNotContact, explanation, links) => {
      open({
        record: contact({ email: 'maria@example.com', organization_id: 'org-1', organization_name: 'ACME' }),
        organizationDoNotContact,
      })
      await loaded()
      await userEvent.click(screen.getByRole('button', { name: 'maria@example.com' }))
      const dialog = await screen.findByRole('dialog')
      await waitFor(() => {
        expect(dialog).toHaveTextContent(explanation)
        expect(within(dialog).queryAllByRole('link', { name: 'Set the contact basis' })).toHaveLength(links)
      }, slow)
    },
    20000,
  )

  test('offers no way to set the basis on an archived contact', async () => {
    open({ record: contact({ email: 'maria@example.com', archived_at: '2026-12-27T10:00:00Z' }) })
    await loaded()
    await userEvent.click(screen.getByRole('button', { name: 'maria@example.com' }))
    expect(await screen.findByRole('dialog')).toHaveTextContent('No contact basis is recorded')
    expect(screen.queryByRole('link', { name: 'Set the contact basis' })).not.toBeInTheDocument()
  }, 20000)

  test.each([
    ['its organization', { organization_id: 'org-1', organization_name: 'ACME' }, 'ACME', 'org-1'],
    ['no organization', {}, '', null],
  ] as const)(
    '"New deal" starts with the contact and %s',
    async (_, fields, shown, sentId) => {
      open({ url: '/contacts/contact-1?tab=deals', record: contact(fields) })
      const sent: unknown[] = []
      server.use(
        http.post('/deals/', async ({ request, response }) => {
          sent.push(await request.clone().json())
          return response(201).json(deal())
        }),
      )
      await userEvent.click(await screen.findByRole('link', { name: 'New deal' }, slow))
      const title = await screen.findByRole('textbox', { name: 'Title' }, slow)
      expect(screen.getByRole('combobox', { name: 'Contact' })).toHaveValue('Maria Huber')
      expect(screen.getByRole('combobox', { name: 'Organization' })).toHaveValue(shown)
      await userEvent.type(title, 'Second phase')
      await userEvent.click(screen.getByRole('button', { name: 'Create deal' }))
      await waitFor(() => expect(sent).toHaveLength(1), slow)
      expect(sent[0]).toMatchObject({ contact_id: 'contact-1', organization_id: sentId })
    },
    30000,
  )

  test('"New deal" keeps its contact when the lookup fails, until it loads', async () => {
    open({ url: '/deals/new?contactId=contact-1' })
    let fail = true
    server.use(
      http.get('/contacts/{contact_id}', ({ response }) =>
        fail ? response.untyped(HttpResponse.json({ detail: 'Not found' }, { status: 404 })) : response(200).json(contact()),
      ),
    )
    expect(await screen.findByRole('alert', {}, slow)).toHaveTextContent('Could not load the contact.')
    expect(screen.queryByRole('textbox', { name: 'Title' })).toBeNull()
    fail = false
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }))
    expect(await screen.findByRole('combobox', { name: 'Contact' }, slow)).toHaveValue('Maria Huber')
  }, 30000)

  test('"New deal" can be started without a contact that cannot be loaded', async () => {
    open({ url: '/deals/new?contactId=gone' })
    const sent: unknown[] = []
    server.use(
      http.get('/contacts/{contact_id}', ({ response }) =>
        response.untyped(HttpResponse.json({ detail: 'Not found' }, { status: 404 })),
      ),
      http.post('/deals/', async ({ request, response }) => {
        sent.push(await request.clone().json())
        return response(201).json(deal())
      }),
    )
    await userEvent.click(await screen.findByRole('link', { name: 'Start without a contact' }, slow))
    await userEvent.type(await screen.findByRole('textbox', { name: 'Title' }, slow), 'Second phase')
    await userEvent.click(screen.getByRole('button', { name: 'Create deal' }))
    await waitFor(() => expect(sent).toHaveLength(1), slow)
    expect(sent[0]).toMatchObject({ contact_id: null })
  }, 30000)
})
