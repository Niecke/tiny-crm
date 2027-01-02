import { QueryClientProvider } from '@tanstack/react-query'
import { createMemoryHistory, createRouter, RouterProvider } from '@tanstack/react-router'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { ReactNode } from 'react'
import { beforeEach, describe, expect, test, vi } from 'vitest'
import type { OrganizationRead } from './api/types'
import { routeTree } from './routeTree.gen'
import { contact, me } from './test/fixtures'
import { withQueryClient } from './test/query'
import { http, server, testApi } from './test/server'

vi.mock('./components/AppShell', () => ({ AppShell: ({ children }: { children: ReactNode }) => <>{children}</> }))
vi.mock('./theme', async (importOriginal) => ({ ...(await importOriginal<object>()), useAppliedTheme: () => undefined }))
vi.mock('./token', async (importOriginal) => ({ ...(await importOriginal<object>()), getToken: () => 'token' }))
vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener: () => undefined, removeEventListener: () => undefined }))

// jsdom has no layout, so no scrolling either; the router and the edit form ask for it.
beforeEach(() => {
  window.HTMLElement.prototype.scrollIntoView = vi.fn()
  vi.stubGlobal('scrollTo', () => undefined)
})

const organization = (overrides: Partial<OrganizationRead> = {}): OrganizationRead => ({
  id: 'org-1',
  name: 'Foo GmbH',
  email: 'office@example.com',
  first_contact_basis: 'postal_or_in_person_only',
  do_not_contact: false,
  retention_keep: false,
  contact_count: 1,
  created_at: '2026-09-01T08:00:00Z',
  updated_at: '2026-09-01T08:00:00Z',
  version: 1,
  ...overrides,
})

const page = <T,>(items: T[]) => ({ items, total: items.length, skip: 0, limit: 50 })

function open(record = organization()) {
  server.use(
    http.get('/users/me', ({ response }) => response(200).json(me())),
    http.get('/organizations/{organization_id}', ({ response }) => response(200).json(record)),
    http.get('/organizations/{organization_id}/retention', ({ response }) =>
      response(200).json({ status: 'kept', reasons: ['keep_flag'], last_contact_on: '2026-11-02', due_on: '2028-11-02' }),
    ),
    http.get('/contacts/', ({ response }) => response(200).json(page([contact({ email: 'maria@example.com' })]))),
    http.get('/deals/', ({ response }) => response(200).json(page([]))),
    http.get('/tasks/', ({ response }) => response(200).json(page([]))),
    http.get('/interactions/', ({ response }) => response(200).json(page([]))),
    http.get('/documents/', ({ response }) => response(200).json(page([]))),
    http.get('/notes/', ({ response }) => response(200).json(page([]))),
    http.get('/profiles/', ({ response }) => response(200).json(page([]))),
    http.get('/research/runs/latest', ({ response }) => response(200).json(null)),
  )
  const { queryClient } = withQueryClient()
  const router = createRouter({
    routeTree,
    history: createMemoryHistory({ initialEntries: ['/organizations/org-1'] }),
    context: { api: testApi(), config: { apiUrl: 'http://api.test' }, queryClient } as never,
  })
  render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  )
  return router
}

const slow = { timeout: 15000 }

const press = async (address: string) =>
  userEvent.click(await screen.findByRole('button', { name: address }, slow))

const basisLink = () => screen.queryByRole('link', { name: 'Set the contact basis' })

describe('organization page, blocked email', () => {
  test('leads to the basis on the edit form', async () => {
    const router = open()
    await press('office@example.com')
    await userEvent.click(await screen.findByRole('link', { name: 'Set the contact basis' }))
    const basis = await screen.findByRole('button', { name: /Basis/ }, slow)
    await waitFor(() => expect(basis).toHaveFocus())
    expect(router.state.location.pathname).toBe('/organizations/org-1/edit')
    expect(router.state.location.hash).toBe('first-contact')
  }, 20000)

  test('offers a contact row the way to its own basis', async () => {
    open()
    await press('maria@example.com')
    expect(await screen.findByRole('link', { name: 'Set the contact basis' })).toHaveAttribute(
      'href',
      '/contacts/contact-1/edit#first-contact',
    )
  }, 20000)

  test('offers no link on an archived organization', async () => {
    open(organization({ archived_at: '2026-12-27T10:00:00Z' }))
    await press('office@example.com')
    expect(await screen.findByRole('dialog')).toHaveTextContent('No contact basis is recorded')
    expect(basisLink()).not.toBeInTheDocument()
  }, 20000)

  test('offers a contact row no link when the organization is not to be contacted', async () => {
    open(organization({ do_not_contact: true }))
    await press('maria@example.com')
    expect(await screen.findByRole('dialog')).toHaveTextContent('The organization is marked “Do not contact”')
    expect(basisLink()).not.toBeInTheDocument()
  }, 20000)
})
