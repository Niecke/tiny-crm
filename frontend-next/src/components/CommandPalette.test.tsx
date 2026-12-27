import { QueryClientProvider } from '@tanstack/react-query'
import { createMemoryHistory, createRouter, RouterProvider } from '@tanstack/react-router'
import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { HttpResponse } from 'msw'
import { afterEach, describe, expect, test, vi } from 'vitest'
import type { SearchGroup, SearchHit } from '../api/types'
import { navPages } from '../nav'
import { routeTree } from '../routeTree.gen'
import { me } from '../test/fixtures'
import { withQueryClient } from '../test/query'
import { http, server, testApi } from '../test/server'

// The real shell, unlike the page tests: the palette is part of it.
vi.mock('../theme', async (importOriginal) => ({ ...(await importOriginal<object>()), useAppliedTheme: () => undefined }))
vi.mock('../token', async (importOriginal) => ({ ...(await importOriginal<object>()), getToken: () => 'token' }))
vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener: () => undefined, removeEventListener: () => undefined }))

const hit = (type: SearchHit['type'], id: string, title: string): SearchHit => ({ type, id, title })
const group = (...items: SearchHit[]): SearchGroup => ({ type: items[0].type, total: items.length, items })

const slow = { timeout: 5000 }
const results = () => screen.getByRole('listbox', { name: 'Results' })
const rows = () => within(results()).getAllByRole('option')
const field = () => screen.getByRole('textbox', { name: 'Search pages and records' })
const queryField = () => screen.queryByRole('textbox', { name: 'Search pages and records' })
const ctrlK = () => userEvent.keyboard('{Control>}k{/Control}')

// Starts on the retention page, and waits until the shell is there. The pages a
// test jumps to make requests of their own; where it ends up is the URL.
async function open(search: (q: string) => SearchGroup[] | null = () => []) {
  const searches: string[] = []
  server.use(
    http.get('/users/me', ({ response }) => response(200).json(me())),
    http.get('/captures/count', ({ response }) => response(200).json({ new: 0 })),
    http.get('/proposals/count', ({ response }) => response(200).json({ pending: 0 })),
    http.get('/retention/count', ({ response }) => response(200).json({ pending: 0 })),
    http.get('/tasks/', ({ response }) => response(200).json({ items: [], total: 0, skip: 0, limit: 1 })),
    http.get('/watches/', ({ response }) => response(200).json({ items: [], total: 0, skip: 0, limit: 1 })),
    http.get('/retention/', ({ response }) => response(200).json({ items: [], total: 0, skip: 0, limit: 25 })),
    http.get('/search/', ({ request, response }) => {
      const q = new URL(request.url).searchParams.get('q') ?? ''
      searches.push(q)
      const groups = search(q)
      if (!groups) return response.untyped(HttpResponse.json({ detail: 'boom' }, { status: 500 }))
      return response(200).json({ q, groups })
    }),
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
  await screen.findByText('Nothing is due for deletion.', undefined, slow)
  return { router, searches, path: () => router.state.location.pathname, location: () => router.state.location }
}

describe('command palette', () => {
  afterEach(() => vi.restoreAllMocks())

  test('opens with the field focused, and closes on one Escape or Ctrl+K again', async () => {
    await open()
    await ctrlK()
    expect(field()).toHaveFocus()
    await userEvent.keyboard('cont{Escape}')
    await waitFor(() => expect(queryField()).not.toBeInTheDocument())

    await ctrlK()
    expect(field()).toHaveValue('')
    await ctrlK()
    await waitFor(() => expect(queryField()).not.toBeInTheDocument())
  }, 20000)

  test('opens from a text field, and the browser does not act on the key', async () => {
    await open()
    const appBar = screen.getByRole('combobox', { name: 'Search everything' })
    await userEvent.click(appBar)
    const event = new KeyboardEvent('keydown', { key: 'k', ctrlKey: true, bubbles: true, cancelable: true })
    appBar.dispatchEvent(event)
    expect(event.defaultPrevented).toBe(true)
    expect(await screen.findByRole('dialog', { name: 'Command palette' })).toBeInTheDocument()
  }, 20000)

  test('is Cmd+K on a Mac, where Ctrl+K stays the field its own', async () => {
    vi.spyOn(navigator, 'platform', 'get').mockReturnValue('MacIntel')
    await open()
    await ctrlK()
    expect(queryField()).not.toBeInTheDocument()
    await userEvent.keyboard('{Meta>}k{/Meta}')
    expect(field()).toHaveFocus()
  }, 20000)

  test('stays closed over another dialog', async () => {
    await open()
    await userEvent.click(screen.getAllByRole('button', { name: 'Quick note' })[0])
    await screen.findByRole('dialog', { name: 'Quick note' })
    await ctrlK()
    expect(queryField()).not.toBeInTheDocument()
  }, 20000)

  test('lists every page for no text, without searching', async () => {
    const { searches } = await open()
    await ctrlK()
    expect(rows().map((r) => r.textContent)).toEqual(navPages.map((p) => p.label))
    expect(searches).toEqual([])
  }, 20000)

  test('opens the first matching page on Enter', async () => {
    const { path } = await open()
    await ctrlK()
    await userEvent.keyboard('cont{Enter}')
    await waitFor(() => expect(path()).toBe('/contacts'))
    expect(queryField()).not.toBeInTheDocument()
  }, 20000)

  test('opens a clicked page', async () => {
    const { path } = await open()
    await ctrlK()
    await userEvent.click(within(results()).getByRole('option', { name: 'Deals' }))
    await waitFor(() => expect(path()).toBe('/deals'))
    expect(queryField()).not.toBeInTheDocument()
  }, 20000)

  test('shows contacts but not tasks, and Enter opens the first contact', async () => {
    const { path, searches } = await open(() => [
      group(hit('contacts', 'c-1', 'Jane Doe'), hit('contacts', 'c-2', 'John Doe')),
      group(hit('tasks', 't-1', 'Call Doe')),
    ])
    await ctrlK()
    await userEvent.keyboard('doe')
    await screen.findByRole('option', { name: 'Jane Doe' }, slow)
    expect(screen.queryByText('Call Doe')).not.toBeInTheDocument()
    expect(rows().map((r) => r.textContent)).toEqual(['Jane Doe', 'John Doe', 'See all results for “doe”'])
    expect(searches).toEqual(['doe'])
    await waitFor(() => expect(field()).toHaveAttribute('aria-activedescendant', rows()[0].id))
    await userEvent.keyboard('{Enter}')
    await waitFor(() => expect(path()).toBe('/contacts/c-1'))
  }, 20000)

  test('never shows or opens what was found for an earlier text', async () => {
    const { path, searches } = await open((q) => (q === 'doe' ? [group(hit('contacts', 'c-1', 'Jane Doe'))] : []))
    await ctrlK()
    await userEvent.keyboard('doe')
    await screen.findByRole('option', { name: 'Jane Doe' }, slow)
    await userEvent.keyboard('x')
    expect(screen.queryByRole('option', { name: 'Jane Doe' })).not.toBeInTheDocument()
    await userEvent.keyboard('{Enter}')
    expect(path()).toBe('/retention')
    await waitFor(() => expect(searches).toContain('doex'), slow)
    expect(await screen.findByText('Nothing found.', undefined, slow)).toBeInTheDocument()
  }, 20000)

  test('offers all results when only other types were found', async () => {
    const { location } = await open(() => [group(hit('tasks', 't-1', 'Call Doe'))])
    await ctrlK()
    await userEvent.keyboard('doe')
    await userEvent.click(await screen.findByRole('option', { name: /See all results/ }, slow))
    await waitFor(() => expect(location().pathname).toBe('/search'))
    expect(location().search).toEqual({ q: 'doe' })
  }, 20000)

  test('says when the search failed, and still opens pages', async () => {
    const { path } = await open(() => null)
    await ctrlK()
    await userEvent.keyboard('cont')
    expect(await screen.findByRole('alert', undefined, slow)).toHaveTextContent('Search failed:')
    await userEvent.keyboard('{Enter}')
    await waitFor(() => expect(path()).toBe('/contacts'))
  }, 20000)

  test('moves through the rows with Up and Down', async () => {
    const { path } = await open()
    await ctrlK()
    await userEvent.keyboard('s')
    const active = () => document.getElementById(field().getAttribute('aria-activedescendant') ?? '')
    await waitFor(() => expect(active()).toBe(rows()[0]))
    await userEvent.keyboard('{ArrowDown}{ArrowDown}{ArrowUp}')
    expect(active()).toBe(rows()[1])
    await userEvent.keyboard('{Enter}')
    await waitFor(() => expect(path()).toBe('/system'))
  }, 20000)

  test('opens the first row on Enter after a paste, which highlights none', async () => {
    const { path } = await open(() => [group(hit('contacts', 'c-1', 'Jane Doe'))])
    await ctrlK()
    await userEvent.paste('jane')
    await screen.findByRole('option', { name: 'Jane Doe' }, slow)
    await userEvent.keyboard('{Enter}')
    await waitFor(() => expect(path()).toBe('/contacts/c-1'))
    expect(queryField()).not.toBeInTheDocument()
  }, 20000)

  test('opens the first row on Enter after a Backspace', async () => {
    const { path } = await open()
    await ctrlK()
    await userEvent.keyboard('contx{Backspace}{Enter}')
    await waitFor(() => expect(path()).toBe('/contacts'))
  }, 20000)

  test('closes on a click outside', async () => {
    await open()
    await ctrlK()
    await userEvent.click(document.querySelector('.modal-overlay')!)
    await waitFor(() => expect(queryField()).not.toBeInTheDocument())
  }, 20000)

  test('stays closed with Shift or Alt, and ignores a keydown without a key', async () => {
    await open()
    await userEvent.keyboard('{Control>}{Shift>}k{/Shift}{/Control}')
    await userEvent.keyboard('{Control>}{Alt>}k{/Alt}{/Control}')
    expect(queryField()).not.toBeInTheDocument()

    const errors: unknown[] = []
    const onError = (e: ErrorEvent) => errors.push(e.error)
    window.addEventListener('error', onError)
    const event = new KeyboardEvent('keydown', { bubbles: true })
    Object.defineProperty(event, 'key', { value: undefined })
    document.body.dispatchEvent(event)
    window.removeEventListener('error', onError)
    expect(errors).toEqual([])
  }, 20000)

  test('closes when the browser goes back', async () => {
    const { path, router } = await open()
    await ctrlK()
    await userEvent.keyboard('deals{Enter}')
    await waitFor(() => expect(path()).toBe('/deals'))
    await ctrlK()
    act(() => router.history.back())
    await waitFor(() => expect(path()).toBe('/retention'))
    await waitFor(() => expect(queryField()).not.toBeInTheDocument())
  }, 20000)

  test('is a search field in the phone menu', async () => {
    const { path } = await open()
    await userEvent.click(screen.getByRole('button', { name: 'Menu' }))
    const menu = await screen.findByRole('dialog', { name: 'Menu' })
    expect(field()).not.toHaveFocus()
    await ctrlK()
    expect(screen.queryByRole('dialog', { name: 'Command palette' })).not.toBeInTheDocument()

    await userEvent.type(field(), 'cont')
    expect(within(menu).queryByRole('navigation', { name: 'Main' })).not.toBeInTheDocument()
    expect(within(menu).getByRole('option', { name: 'Contacts' })).toBeInTheDocument()

    await userEvent.clear(field())
    expect(within(menu).getByRole('navigation', { name: 'Main' })).toBeInTheDocument()

    await userEvent.type(field(), 'cont')
    await userEvent.click(within(menu).getByRole('option', { name: 'Contacts' }))
    await waitFor(() => expect(path()).toBe('/contacts'))
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Menu' })).not.toBeInTheDocument())
  }, 20000)
})
