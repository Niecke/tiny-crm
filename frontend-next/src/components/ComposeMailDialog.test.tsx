import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { HttpResponse } from 'msw'
import { describe, expect, test, vi } from 'vitest'
import type { components } from '../api/schema'
import type { ContactRead } from '../api/types'
import { contact } from '../test/fixtures'
import { withQueryClient } from '../test/query'
import { http, server, testApi } from '../test/server'
import { WriteEmail } from './ComposeMailDialog'
import { MailFailureNotice } from './MailFailureNotice'

vi.mock('@tanstack/react-router', () => ({
  useRouteContext: () => ({ api: testApi() }),
}))

type GoogleStatus = components['schemas']['GoogleStatus']

const maria = (over: Partial<ContactRead> = {}) =>
  contact({ email: 'maria@acme.example', first_contact_basis: 'existing_relationship', ...over })

const google = (mail_sending: boolean): GoogleStatus => ({
  configured: true,
  connected: true,
  email: 'me@gmail.example',
  label: 'tinyCRM',
  conflict_count: 0,
  matching_confirmed: true,
  mail: { enabled: false, backfill_pending: 0, ai_evaluation: false },
  mail_sending,
})

type Answer = () => HttpResponse<{ detail: string }> | Promise<HttpResponse<{ detail: string }>>

function setup({ to = maria(), sending = true, refuse }: { to?: ContactRead; sending?: boolean; refuse?: Answer } = {}) {
  const bodies: unknown[] = []
  let asked = false
  server.use(
    http.get('/google/status', ({ response }) => {
      asked = true
      return response(200).json(google(sending))
    }),
    http.post('/contacts/{contact_id}/mail', async ({ request, response }) => {
      bodies.push(await request.json())
      return response.untyped(refuse ? await refuse() : HttpResponse.json({}, { status: 201 }))
    }),
  )
  const { wrapper } = withQueryClient()
  const view = render(<WriteEmail contact={to} />, { wrapper })
  render(<MailFailureNotice />, { wrapper })
  return { bodies, asked: () => asked, leave: view.unmount }
}

const open = async () => userEvent.click(await screen.findByRole('button', { name: 'Write email' }))
const field = (name: string) => screen.getByRole('textbox', { name })
const sendButton = () => screen.getByRole('button', { name: /^(Send|Sending…)$/ })

async function write() {
  await userEvent.type(field('Subject'), 'Our offer')
  await userEvent.type(field('Text'), 'Hello Maria')
}

describe('ComposeMailDialog', () => {
  test('sends what was written, with a follow-up of ten days, and closes', async () => {
    const { bodies } = setup()
    await open()
    expect(field('From')).toHaveValue('me@gmail.example')
    expect(sendButton()).toBeDisabled()

    await write()
    await userEvent.click(sendButton())

    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(bodies).toEqual([
      { to: 'maria@acme.example', subject: 'Our offer', text: 'Hello Maria', follow_up_days: 10 },
    ])
    // The draft is gone once it was sent.
    await open()
    expect(field('Subject')).toHaveValue('')
  })

  test('offers both addresses', async () => {
    const { bodies } = setup({ to: maria({ email_secondary: 'maria@home.example' }) })
    await open()
    await userEvent.click(screen.getByRole('button', { name: /To/ }))
    await userEvent.click(screen.getByRole('option', { name: 'maria@home.example' }))
    await write()
    await userEvent.click(sendButton())

    await waitFor(() => expect(bodies).toHaveLength(1))
    expect(bodies[0]).toMatchObject({ to: 'maria@home.example' })
  })

  test('a refusal keeps the text, also across closing the dialog', async () => {
    setup({ refuse: () => HttpResponse.json({ detail: 'The mail was not sent: Google said no' }, { status: 502 }) })
    await open()
    await write()
    await userEvent.click(sendButton())
    expect(await screen.findByRole('alert')).toHaveTextContent('Google said no')
    // Focus stays in the dialog, so Escape and Tab still work from the keyboard.
    expect(screen.getByRole('alert')).toHaveFocus()

    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    await open()

    expect(field('Text')).toHaveValue('Hello Maria')
    expect(screen.getByRole('alert')).toHaveTextContent('Google said no')
  })

  test('with no answer it says to look in Gmail first', async () => {
    setup({ refuse: () => HttpResponse.error() as HttpResponse<never> })
    await open()
    await write()
    await userEvent.click(sendButton())

    expect(await screen.findByRole('alert')).toHaveTextContent('Check the Sent folder')
  })

  test('cannot be sent twice while it is on its way', async () => {
    let release = () => {}
    const held = new Promise<void>((resolve) => (release = resolve))
    const { bodies } = setup({
      refuse: async () => {
        await held
        return HttpResponse.json({ detail: 'no' }, { status: 502 })
      },
    })
    await open()
    await write()
    await userEvent.click(sendButton())

    expect(await screen.findByRole('button', { name: 'Sending…' })).toBeDisabled()
    // Closing does not call the mail back, so nothing offers to cancel it.
    expect(screen.queryByRole('button', { name: 'Cancel' })).toBeNull()
    expect(screen.getByRole('button', { name: 'Close' })).toBeEnabled()
    expect(screen.getByRole('dialog')).toHaveTextContent('Sending continues')
    release()
    await screen.findByRole('alert')
    expect(bodies).toHaveLength(1)
  })

  test.each(['closed', 'left'])('reports a failure once the dialog was %s', async (how) => {
    let release = () => {}
    const held = new Promise<void>((resolve) => (release = resolve))
    const { leave } = setup({
      refuse: async () => {
        await held
        return HttpResponse.json({ detail: 'Google said no' }, { status: 502 })
      },
    })
    await open()
    await write()
    await userEvent.click(sendButton())
    await userEvent.click(screen.getByRole('button', { name: 'Close' }))
    if (how === 'left') leave()
    release()

    const notice = await screen.findByRole('alert')
    expect(notice).toHaveTextContent('Problem with your mail “Our offer” to')
    expect(notice).toHaveTextContent('Google said no')
    await userEvent.click(screen.getByRole('button', { name: 'Dismiss' }))
    await waitFor(() => expect(screen.queryByRole('alert')).toBeNull())
  })

  test.each([
    ['sending is off', { sending: false }],
    ['there is no basis for email', { to: maria({ first_contact_basis: 'postal_or_in_person_only' }) }],
    ['they are do-not-contact', { to: maria({ do_not_contact: true }) }],
    ['there is no address', { to: maria({ email: null }) }],
    ['the contact is archived', { to: maria({ archived_at: '2026-12-01T00:00:00Z' }) }],
  ])('is not offered when %s', async (_, options) => {
    const { asked } = setup(options)
    await waitFor(() => expect(asked()).toBe(true))
    // Long enough for the answer to have been rendered.
    await new Promise((resolve) => setTimeout(resolve, 50))
    expect(screen.queryByRole('button', { name: 'Write email' })).toBeNull()
  })
})
