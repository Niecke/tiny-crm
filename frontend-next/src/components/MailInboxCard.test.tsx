import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { ReactNode } from 'react'
import { describe, expect, test, vi } from 'vitest'
import type { MailInboxStatus } from '../mailInbox'
import { withQueryClient } from '../test/query'
import { http, server, testApi } from '../test/server'
import { MailInboxCard } from './MailInboxCard'

vi.mock('@tanstack/react-router', () => ({
  useRouteContext: () => ({ api: testApi() }),
  Link: ({ children }: { children: ReactNode }) => <a href="/interactions">{children}</a>,
}))

const inbox = (over: Partial<MailInboxStatus> = {}): MailInboxStatus => ({
  configured: true,
  enabled: true,
  senders: [],
  created_at: '2026-12-01T10:00:00Z',
  last_used_at: null,
  ...over,
})

// A backend holding one status, changed by what the card sends.
function setup(initial: MailInboxStatus) {
  let current = initial
  const bodies: unknown[] = []
  server.use(
    http.get('/users/me/mail-inbox', ({ response }) => response(200).json(current)),
    http.post('/users/me/mail-inbox', ({ response }) => {
      current = inbox()
      return response(201).json({ address: 'abc123@inbox.example.com', created_at: '2026-12-01T10:00:00Z' })
    }),
    http.patch('/users/me/mail-inbox', async ({ request, response }) => {
      const body = await request.json()
      bodies.push(body)
      current = { ...current, senders: body.senders }
      return response(200).json(current)
    }),
  )
  const { wrapper } = withQueryClient()
  render(<MailInboxCard />, { wrapper })
  return bodies
}

describe('MailInboxCard', () => {
  test('says when receiving mail is not set up, and offers nothing', async () => {
    setup(inbox({ configured: false, enabled: false }))

    expect(await screen.findByText('Receiving mail is not set up on this server.')).toBeInTheDocument()
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
  })

  test('shows the address once the inbox is turned on', async () => {
    setup(inbox({ enabled: false }))

    await userEvent.click(await screen.findByRole('button', { name: 'Turn on email inbox' }))

    expect(await screen.findByRole('textbox', { name: 'Email inbox address' })).toHaveValue('abc123@inbox.example.com')
    expect(screen.getByText('It is shown only once.')).toBeInTheDocument()
  })

  test('saves an added and a removed sender as the whole list', async () => {
    const bodies = setup(inbox({ senders: ['old@example.org'] }))

    await userEvent.type(await screen.findByRole('textbox', { name: 'Sender address' }), 'me@work.example')
    await userEvent.click(screen.getByRole('button', { name: 'Add' }))

    expect(await screen.findByText('me@work.example')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Remove old@example.org' }))
    await waitFor(() => expect(screen.queryByText('old@example.org')).not.toBeInTheDocument())
    expect(bodies).toEqual([{ senders: ['old@example.org', 'me@work.example'] }, { senders: ['me@work.example'] }])
  })

  test('words an address the server refuses, and keeps what was typed', async () => {
    setup(inbox())
    server.use(http.patch('/users/me/mail-inbox', ({ response }) => response(422).json({ detail: [] })))

    const field = await screen.findByRole('textbox', { name: 'Sender address' })
    await userEvent.type(field, 'me@gmail')
    await userEvent.click(screen.getByRole('button', { name: 'Add' }))

    expect(await screen.findByRole('alert')).toHaveTextContent('Enter a valid email address.')
    expect(field).toHaveValue('me@gmail')
  })

  test('lists the Gmail steps only while the inbox is on', async () => {
    setup(inbox({ enabled: false }))

    const turnOn = await screen.findByRole('button', { name: 'Turn on email inbox' })
    expect(screen.queryByRole('heading', { name: 'File incoming mail from Gmail' })).not.toBeInTheDocument()

    await userEvent.click(turnOn)
    expect(await screen.findByRole('heading', { name: 'File incoming mail from Gmail' })).toBeInTheDocument()
    expect(screen.getAllByRole('listitem').some((item) => item.textContent?.includes('Create filter'))).toBe(true)
  })

  test("shows Gmail's code and link while there is a confirmation", async () => {
    const link = 'https://mail.google.com/mail/vf-abc'
    setup(inbox({ forwarding: { code: '123456789', link, received_at: '2026-12-01T10:00:00Z' } }))

    expect(await screen.findByText('123456789')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Open confirmation in Gmail' })).toHaveAttribute('href', link)
  })

  test('shows a confirmation that arrived after the first request, on demand', async () => {
    setup(inbox({ forwarding: null }))

    const check = await screen.findByRole('button', { name: 'Check for confirmation' })
    server.use(
      http.get('/users/me/mail-inbox', ({ response }) =>
        response(200).json(
          inbox({ forwarding: { code: '123456789', link: null, received_at: '2026-12-01T10:00:00Z' } }),
        ),
      ),
    )
    await userEvent.click(check)

    expect(await screen.findByText('123456789')).toBeInTheDocument()
  })

  test('shows no confirmation when there is none', async () => {
    setup(inbox({ forwarding: null }))

    expect(await screen.findByRole('heading', { name: 'File incoming mail from Gmail' })).toBeInTheDocument()
    expect(screen.queryByText('Gmail asks to confirm forwarding')).not.toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'Open confirmation in Gmail' })).not.toBeInTheDocument()
  })
})
