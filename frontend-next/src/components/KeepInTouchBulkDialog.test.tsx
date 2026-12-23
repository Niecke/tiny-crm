import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, test, vi } from 'vitest'
import { contact } from '../test/fixtures'
import { withQueryClient } from '../test/query'
import { http, server, testApi } from '../test/server'
import { KeepInTouchBulkDialog } from './KeepInTouchBulkDialog'

function setup(updated = 4) {
  const bodies: unknown[] = []
  server.use(
    http.get('/contacts/', ({ response }) => response(200).json({ items: [contact()], total: 12, skip: 0, limit: 25 })),
    http.post('/keep-in-touch/bulk', async ({ request, response }) => {
      bodies.push(await request.json())
      return response(200).json({ updated })
    }),
  )
  const { wrapper } = withQueryClient()
  render(<KeepInTouchBulkDialog api={testApi()} tags={['partner', 'agency']} isOpen onOpenChange={vi.fn()} />, { wrapper })
  return bodies
}

describe('KeepInTouchBulkDialog', () => {
  test('says which tags and how many contacts, and that the other filters do not apply', async () => {
    setup()
    expect(await screen.findByText(/12 contacts/)).toHaveTextContent('“partner” and “agency”')
    expect(screen.getByText(/other filters do not apply/)).toBeInTheDocument()
  })

  test('sets 90 days by default and reports how many changed', async () => {
    const bodies = setup(4)
    await userEvent.click(await screen.findByRole('button', { name: 'Set' }))
    await waitFor(() => expect(bodies).toEqual([{ tags: ['partner', 'agency'], keep_in_touch_days: 90 }]))
    expect(await screen.findByText('4 contacts changed.')).toBeInTheDocument()
  })

  test('Off sends null', async () => {
    const bodies = setup()
    await userEvent.click(await screen.findByRole('button', { name: /90 days/ }))
    await userEvent.click(await screen.findByRole('option', { name: 'Off' }))
    await userEvent.click(screen.getByRole('button', { name: 'Set' }))
    await waitFor(() => expect(bodies).toEqual([{ tags: ['partner', 'agency'], keep_in_touch_days: null }]))
  })
})
