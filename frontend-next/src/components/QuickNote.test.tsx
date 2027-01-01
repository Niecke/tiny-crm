import { QueryClientProvider, QueryObserver } from '@tanstack/react-query'
import { createMemoryHistory, createRootRouteWithContext, createRoute, createRouter, Outlet, RouterProvider } from '@tanstack/react-router'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, test, vi } from 'vitest'
import { notesQuery } from '../notes'
import { note } from '../test/fixtures'
import { withQueryClient } from '../test/query'
import { http, server, testApi } from '../test/server'
import { type NoteLink, QuickNoteDialog } from './QuickNote'

// The dialog alone, under a route with the id it takes its context from.
function open(link?: NoteLink) {
  const onOpenChange = vi.fn()
  const calls: string[] = []
  const bodies: unknown[] = []
  server.use(
    http.post('/notes/', async ({ request, response }) => {
      const body = await request.json()
      bodies.push(body)
      return response(201).json(note({ body: body.body, title: body.body.split('\n')[0] }))
    }),
    http.post('/notes/{note_id}/archive', ({ params, response }) => {
      calls.push(`archive ${params.note_id}`)
      return response(200).json(note())
    }),
    http.delete('/notes/{note_id}', ({ params, response }) => {
      calls.push(`delete ${params.note_id}`)
      return response(204).empty()
    }),
  )
  const root = createRootRouteWithContext()({ component: Outlet })
  const authed = createRoute({ getParentRoute: () => root, id: '_authed', component: Outlet })
  const page = createRoute({
    getParentRoute: () => authed,
    path: '/',
    component: () => <QuickNoteDialog isOpen onOpenChange={onOpenChange} link={link} />,
  })
  const { queryClient } = withQueryClient()
  const router = createRouter({
    routeTree: root.addChildren([authed.addChildren([page])]),
    history: createMemoryHistory({ initialEntries: ['/'] }),
    context: { api: testApi() } as never,
  })
  render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router as never} />
    </QueryClientProvider>,
  )
  return { calls, bodies, onOpenChange, queryClient }
}

const field = () => screen.findByRole('textbox', { name: 'Note' }, { timeout: 5000 })

describe('quick note', () => {
  test('saves several lines and clears the field for the next one', async () => {
    const { bodies } = open()
    await userEvent.type(await field(), 'Met Ada{Enter}wants a quote')
    expect(bodies).toEqual([])
    await userEvent.keyboard('{Control>}{Enter}{/Control}')

    await waitFor(() => expect(bodies).toEqual([{ body: 'Met Ada\nwants a quote' }]))
    expect(await screen.findByText(/1 saved/)).toHaveTextContent('1 saved — last: Met Ada')
    expect(await field()).toHaveValue('')
    expect(await field()).toHaveFocus()
  }, 20000)

  test('takes no typing while a save is under way, so none is lost', async () => {
    open()
    let answer = () => {}
    const held = new Promise<void>((resolve) => (answer = resolve))
    server.use(
      http.post('/notes/', async ({ response }) => {
        await held
        return response(201).json(note())
      }),
    )
    await userEvent.type(await field(), 'First')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(async () => expect(await field()).toHaveAttribute('readonly'))
    await userEvent.type(await field(), 'Second')
    expect(await field()).toHaveValue('First')

    answer()
    await waitFor(async () => expect(await field()).toHaveValue(''))
    expect(await field()).not.toHaveAttribute('readonly')
  }, 20000)

  test('closes on Escape from the note field', async () => {
    const { onOpenChange } = open()
    await userEvent.type(await field(), 'Draft')
    await userEvent.keyboard('{Escape}')
    expect(onOpenChange).toHaveBeenCalledWith(false)
  }, 20000)

  test('takes the next note while the lists still reload', async () => {
    const { queryClient } = open()
    await field()
    // A list on screen whose reload is never answered.
    let lists = 0
    server.use(
      http.get('/notes/', async ({ response }) => {
        if (++lists > 1) await new Promise(() => undefined)
        return response(200).json({ items: [], total: 0, skip: 0, limit: 25 })
      }),
    )
    const unsubscribe = new QueryObserver(queryClient, notesQuery(testApi(), {})).subscribe(() => undefined)
    await waitFor(() => expect(lists).toBe(1))

    await userEvent.type(await field(), 'First')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(lists).toBe(2))
    await waitFor(async () => expect(await field()).toHaveValue(''))
    expect(await field()).not.toHaveAttribute('readonly')
    unsubscribe()
  }, 20000)

  test('says when a note is too long to save', async () => {
    const { bodies } = open()
    await userEvent.click(await field())
    await userEvent.paste('x'.repeat(20_001))

    expect(screen.getByText(/at most 20.000 characters/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled()
    await userEvent.keyboard('{Control>}{Enter}{/Control}')
    expect(bodies).toEqual([])
  }, 20000)

  test('undoes the last one by archiving, then deleting', async () => {
    const { calls } = open()
    await userEvent.type(await field(), 'Typo')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    await userEvent.click(await screen.findByRole('button', { name: 'Undo' }))

    await waitFor(() => expect(calls).toEqual(['archive note-1', 'delete note-1']))
    await waitFor(() => expect(screen.queryByText(/saved —/)).not.toBeInTheDocument())
  }, 20000)

  test('files the note under the record it was opened from', async () => {
    const { bodies } = open({ deal: { id: 'deal-1', title: 'Platform migration' } })
    await userEvent.type(await field(), 'Call them')
    expect(screen.getByText('Platform migration')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(bodies).toEqual([{ body: 'Call them', deal_id: 'deal-1' }]))
  }, 20000)

  test('names every link and sends them all', async () => {
    const { bodies } = open({
      deal: { id: 'deal-1', title: 'Platform migration' },
      contact: { id: 'contact-1', name: 'Maria Huber' },
      organization: { id: 'org-1', name: 'ACME' },
    })
    await userEvent.type(await field(), 'Call them')
    expect(screen.getByText('Platform migration, Maria Huber, ACME')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() =>
      expect(bodies).toEqual([{ body: 'Call them', contact_id: 'contact-1', organization_id: 'org-1', deal_id: 'deal-1' }]),
    )
  }, 20000)
})
