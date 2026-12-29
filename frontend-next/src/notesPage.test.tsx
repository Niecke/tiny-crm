import { QueryClientProvider } from '@tanstack/react-query'
import { createMemoryHistory, createRouter, RouterProvider } from '@tanstack/react-router'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { ReactNode } from 'react'
import { describe, expect, test, vi } from 'vitest'
import type { NoteRead } from './api/types'
import { noteAddresses } from './notes'
import { routeTree } from './routeTree.gen'
import { me, note } from './test/fixtures'
import { withQueryClient } from './test/query'
import { http, server, testApi } from './test/server'

vi.mock('./components/AppShell', () => ({ AppShell: ({ children }: { children: ReactNode }) => <>{children}</> }))
vi.mock('./theme', async (importOriginal) => ({ ...(await importOriginal<object>()), useAppliedTheme: () => undefined }))
vi.mock('./token', async (importOriginal) => ({ ...(await importOriginal<object>()), getToken: () => 'token' }))
vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener: () => undefined, removeEventListener: () => undefined }))
vi.stubGlobal('scrollTo', () => undefined)

const slow = { timeout: 5000 }

const linked = note({
  id: 'note-2',
  body: 'Quote sent\nsee https://example.com/quote.',
  title: 'Quote sent',
  contact_id: 'contact-1',
  contact_name: 'Maria Huber',
})

function open(url: string, record: NoteRead = linked) {
  const asked: URLSearchParams[] = []
  const saved: unknown[] = []
  const page = <T,>(items: T[]) => ({ items, total: items.length, skip: 0, limit: 25 })
  server.use(
    http.get('/users/me', ({ response }) => response(200).json(me())),
    http.get('/notes/', ({ request, response }) => {
      asked.push(new URL(request.url).searchParams)
      return response(200).json(page([record, note()]))
    }),
    http.get('/notes/{note_id}', ({ response }) => response(200).json(record)),
    http.patch('/notes/{note_id}', async ({ request, response }) => {
      saved.push(await request.json())
      return response(200).json({ ...record, version: 2 })
    }),
    http.get('/contacts/', ({ response }) => response.untyped(Response.json(page([])))),
    http.get('/organizations/', ({ response }) =>
      response.untyped(Response.json(page([{ id: 'org-1', name: 'ACME', domain: null }]))),
    ),
    http.get('/deals/', ({ response }) => response.untyped(Response.json(page([])))),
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
  return { asked, saved, router }
}

describe('notes pages', () => {
  test('lists notes with their links and filters for the unlinked', async () => {
    const { asked } = open('/notes')
    expect(await screen.findByRole('link', { name: 'Quote sent' }, slow)).toHaveAttribute('href', '/notes/note-2')
    expect(screen.getByRole('link', { name: 'Maria Huber' })).toHaveAttribute('href', '/contacts/contact-1')

    await userEvent.click(screen.getByRole('checkbox', { name: 'Not linked' }))
    await waitFor(() => expect(asked.at(-1)!.get('unlinked')).toBe('true'))
  }, 20000)

  test('leads back to the list as it was filtered', async () => {
    open('/notes?unlinked=true')
    await userEvent.click(await screen.findByRole('link', { name: 'Quote sent' }, slow))
    expect(await screen.findByRole('link', { name: '← Notes' }, slow)).toHaveAttribute('href', '/notes?unlinked=true')
  }, 20000)

  test('takes a new link for a note too long to save, but no longer text', async () => {
    const long = { ...linked, body: 'x'.repeat(20_001) }
    const { saved } = open('/notes/note-2', long)
    const text = await screen.findByRole('textbox', { name: 'Note' }, slow)
    expect(screen.queryByText(/at most/)).not.toBeInTheDocument()

    await userEvent.type(text, 'y')
    expect(screen.getByText(/at most 20.000 characters/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled()

    await userEvent.type(text, '{Backspace}')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(saved).toEqual([{ contact_id: 'contact-1', organization_id: null, deal_id: null, version: 1 }]))
  }, 20000)

  test('saves the text, a new link and a cleared one', async () => {
    const { saved } = open('/notes/note-2')
    const text = await screen.findByRole('textbox', { name: 'Note' }, slow)
    expect(screen.getByRole('link', { name: 'https://example.com/quote' })).toHaveAttribute('target', '_blank')

    await userEvent.type(text, ' Done.')
    await userEvent.clear(screen.getByRole('combobox', { name: 'Contact' }))
    // Leave the field, so its suggestions close and the rest is reachable.
    await userEvent.tab()
    await userEvent.type(screen.getByRole('combobox', { name: 'Organization' }), 'AC')
    await userEvent.click(await screen.findByRole('option', { name: /ACME/ }, slow))
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() =>
      expect(saved).toEqual([
        {
          body: 'Quote sent\nsee https://example.com/quote. Done.',
          contact_id: null,
          organization_id: 'org-1',
          deal_id: null,
          version: 1,
        },
      ]),
    )
  }, 20000)

  test('starts the form again for another note, also after going back', async () => {
    const { saved, router } = open('/notes/note-2')
    const other = note({ id: 'note-3', body: 'Call back', title: 'Call back' })
    server.use(
      http.get('/notes/{note_id}', ({ params, response }) =>
        response(200).json(params.note_id === other.id ? other : linked),
      ),
    )
    const text = () => screen.getByRole('textbox', { name: 'Note' })
    await screen.findByRole('textbox', { name: 'Note' }, slow)

    await router.navigate({ to: '/notes/$noteId', params: { noteId: other.id } })
    await waitFor(() => expect(text()).toHaveValue(other.body), slow)
    router.history.back()
    await waitFor(() => expect(text()).toHaveValue(linked.body), slow)
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))

    // The untouched text is not sent; the links are the first note's own.
    await waitFor(() =>
      expect(saved).toEqual([{ contact_id: 'contact-1', organization_id: null, deal_id: null, version: 1 }]),
    )
  }, 20000)

  test('goes back to an earlier search', async () => {
    const { router } = open('/notes?q=first')
    const field = () => screen.getByRole('searchbox', { name: 'Search notes' })
    await screen.findByRole('searchbox', { name: 'Search notes' }, slow)

    await router.navigate({ to: '/notes', search: { q: 'first', page: 2 } })
    await userEvent.clear(field())
    await userEvent.type(field(), 'second')
    await waitFor(() => expect(router.state.location.search).toEqual({ q: 'second' }), slow)

    router.history.back()
    await waitFor(() => expect(field()).toHaveValue('first'), slow)
    // Past the debounce, which used to put the newer search back.
    await new Promise((resolve) => setTimeout(resolve, 500))
    expect(router.state.location.search).toEqual({ q: 'first' })
  }, 20000)

  test('sends an old inbox link to the note', async () => {
    const { router } = open('/inbox/note-2')
    await screen.findByRole('textbox', { name: 'Note' }, slow)
    expect(router.state.location.pathname).toBe('/notes/note-2')
  }, 20000)

  test('trims a long run of closing brackets from an address at once', () => {
    expect(noteAddresses(`https://a.example/x_(y)${')'.repeat(100_000)}`)).toEqual(['https://a.example/x_(y)'])
  }, 2000)

  test('keeps the punctuation around an address out of the link', () => {
    expect(noteAddresses('(see https://a.example/x_(y)), and http://b.example.')).toEqual([
      'https://a.example/x_(y)',
      'http://b.example',
    ])
  })
})
