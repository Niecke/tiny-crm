import { QueryClientProvider } from '@tanstack/react-query'
import { createMemoryHistory, createRootRouteWithContext, createRoute, createRouter, Outlet, RouterProvider } from '@tanstack/react-router'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, test } from 'vitest'
import { note } from '../test/fixtures'
import { withQueryClient } from '../test/query'
import { http, server, testApi } from '../test/server'
import { type NoteLink, QuickNoteDialog } from './QuickNote'

// The dialog alone, under a route with the id it takes its context from.
function open(link?: NoteLink) {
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
    component: () => <QuickNoteDialog isOpen onOpenChange={() => undefined} link={link} />,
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
  return { calls, bodies }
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
})
