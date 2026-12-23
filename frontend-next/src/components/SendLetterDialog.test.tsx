import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { HttpResponse } from 'msw'
import { describe, expect, test, vi } from 'vitest'
import { letter } from '../test/fixtures'
import { withQueryClient } from '../test/query'
import { http, server, testApi } from '../test/server'
import { SendLetterDialog } from './SendLetterDialog'

vi.mock('@tanstack/react-router', () => ({
  useRouteContext: () => ({ api: testApi() }),
}))

function setup() {
  const bodies: unknown[] = []
  server.use(
    http.post('/letters/{letter_id}/send', async ({ request }) => {
      bodies.push(await request.json())
      return HttpResponse.json(letter({ sent_on: '2026-12-21', version: 4 }))
    }),
  )
  const onSent = vi.fn()
  const { wrapper } = withQueryClient()
  render(<SendLetterDialog letter={letter()} version={3} isOpen onOpenChange={() => {}} onSent={onSent} />, { wrapper })
  return { bodies, onSent }
}

describe('SendLetterDialog', () => {
  test('sends the version the page was opened from, today and a follow-up of ten days', async () => {
    const { bodies, onSent } = setup()
    await userEvent.click(screen.getByRole('button', { name: 'Mark as sent' }))
    await waitFor(() => expect(onSent).toHaveBeenCalled())
    expect(bodies).toHaveLength(1)
    expect(bodies[0]).toMatchObject({ follow_up_days: 10, version: 3 })
    expect(bodies[0]).toHaveProperty('sent_on', expect.stringMatching(/^\d{4}-\d{2}-\d{2}$/))
  })

  test('an empty follow-up sends none', async () => {
    const { bodies, onSent } = setup()
    await userEvent.clear(screen.getByRole('textbox', { name: 'Follow up after (days)' }))
    await userEvent.click(screen.getByRole('button', { name: 'Mark as sent' }))
    await waitFor(() => expect(onSent).toHaveBeenCalled())
    expect(bodies[0]).toMatchObject({ follow_up_days: null })
  })

  test('a follow-up outside 1 to 365 days cannot be sent', async () => {
    setup()
    await userEvent.clear(screen.getByRole('textbox', { name: 'Follow up after (days)' }))
    await userEvent.type(screen.getByRole('textbox', { name: 'Follow up after (days)' }), '400')
    expect(screen.getByRole('button', { name: 'Mark as sent' })).toBeDisabled()
  })

  test('a refusal stays in the dialog and nothing is reported as sent', async () => {
    const { onSent } = setup()
    server.use(
      http.post('/letters/{letter_id}/send', ({ response }) =>
        response.untyped(HttpResponse.json({ detail: 'The letter needs a subject before it is sent' }, { status: 422 })),
      ),
    )
    await userEvent.click(screen.getByRole('button', { name: 'Mark as sent' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('The letter needs a subject')
    expect(onSent).not.toHaveBeenCalled()
  })
})
