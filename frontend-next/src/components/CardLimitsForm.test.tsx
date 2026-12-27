import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, test } from 'vitest'
import type { CardLimitsRead } from '../api/types'
import { meQuery } from '../auth'
import { me } from '../test/fixtures'
import { withQueryClient } from '../test/query'
import { http, server, testApi } from '../test/server'
import { CardLimits } from './CardLimitsForm'

const data: CardLimitsRead = {
  scans_per_window: 30,
  imports_per_window: 30,
  max_waiting_scans: 20,
  window_seconds: 600,
}

const field = (name: string) => screen.getByRole('textbox', { name })

function renderAs(is_superuser: boolean) {
  const api = testApi()
  const { queryClient, wrapper } = withQueryClient()
  queryClient.setQueryData(meQuery(api).queryKey, me({ is_superuser }))
  return { queryClient, ...render(<CardLimits api={api} />, { wrapper }) }
}

describe('CardLimits', () => {
  test('shows a superuser the limits and saves changed ones', async () => {
    const bodies: unknown[] = []
    server.use(
      http.get('/admin/card-limits', ({ response }) => response(200).json(data)),
      http.put('/admin/card-limits', async ({ response, request }) => {
        bodies.push(await request.json())
        return response(200).json({ ...data, scans_per_window: 5 })
      }),
    )
    renderAs(true)

    expect(await screen.findByRole('textbox', { name: 'Card scans' })).toHaveValue('30')
    expect(field('Card imports')).toHaveValue('30')
    expect(field('Scans waiting to be read')).toHaveValue('20')
    await userEvent.clear(field('Card scans'))
    await userEvent.type(field('Card scans'), '5')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Saved.'))
    expect(bodies).toEqual([{ scans_per_window: 5, imports_per_window: 30, max_waiting_scans: 20 }])

    // An edit that is not saved yet takes the message away.
    await userEvent.type(field('Card scans'), '0')
    expect(screen.queryByRole('status')).not.toBeInTheDocument()
  })

  test('names a window of one minute in the singular', async () => {
    server.use(http.get('/admin/card-limits', ({ response }) => response(200).json({ ...data, window_seconds: 60 })))
    renderAs(true)

    expect(await screen.findAllByText('Per user in 1 minute.')).toHaveLength(2)
  })

  test('names a number out of range without sending anything', async () => {
    // No PUT handler is registered: a request would fail the test.
    server.use(http.get('/admin/card-limits', ({ response }) => response(200).json(data)))
    renderAs(true)

    await userEvent.clear(await screen.findByRole('textbox', { name: 'Scans waiting to be read' }))
    await userEvent.type(field('Scans waiting to be read'), '101')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))

    expect(await screen.findByText('A whole number from 1 to 100.')).toBeInTheDocument()
  })

  test('is not there for anyone else, and asks for nothing', () => {
    const { container, queryClient } = renderAs(false)

    expect(container).toBeEmptyDOMElement()
    expect(queryClient.isFetching()).toBe(0)
  })
})
