import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { HttpResponse } from 'msw'
import { describe, expect, test } from 'vitest'
import type { components } from '../api/schema'
import { me } from '../test/fixtures'
import { withQueryClient } from '../test/query'
import { http, server, testApi } from '../test/server'
import { NotificationsCard } from './NotificationsCard'

type Me = components['schemas']['UserRead']

function setup(account: Me = me()) {
  const { queryClient, wrapper: Wrapper } = withQueryClient()
  queryClient.setQueryData<Me>(['me'], account)
  render(
    <Wrapper>
      <NotificationsCard api={testApi()} />
    </Wrapper>,
  )
  return { cached: () => queryClient.getQueryData<Me>(['me']) }
}

// Saves what it is sent into a copy of the account, as the backend does, and
// records the bodies.
function preferences(account: Me = me()) {
  const bodies: unknown[] = []
  server.use(
    http.put('/users/me/preferences', async ({ request, response }) => {
      const body = await request.json()
      bodies.push(body)
      return response(200).json({ ...account, ...JSON.parse(JSON.stringify(body)) })
    }),
  )
  return bodies
}

describe('NotificationsCard', () => {
  test('shows the account as it is saved, and where the digest goes', () => {
    setup(me({ briefing_channel: 'slack', weekly_digest_enabled: false }))

    expect(screen.getByRole('checkbox', { name: /Morning briefing/ })).toBeChecked()
    expect(screen.getByRole('radio', { name: 'Slack' })).toBeChecked()
    expect(screen.getByRole('checkbox', { name: /Weekly outreach digest/ })).not.toBeChecked()
    expect(screen.getByText('Weekly, by mail to alice@example.com')).toBeInTheDocument()
  })

  test('saves a changed channel at once, and only that', async () => {
    const bodies = preferences()
    const { cached } = setup()

    await userEvent.click(screen.getByRole('radio', { name: 'Both' }))

    await waitFor(() => expect(bodies).toEqual([{ briefing_channel: 'both' }]))
    expect(cached()?.briefing_channel).toBe('both')
  })

  test('switches the briefing and the digest off independently', async () => {
    const bodies = preferences()
    setup()

    await userEvent.click(screen.getByRole('checkbox', { name: /Morning briefing/ }))
    await waitFor(() => expect(bodies).toHaveLength(1))
    await userEvent.click(screen.getByRole('checkbox', { name: /Weekly outreach digest/ }))

    await waitFor(() => expect(bodies).toHaveLength(2))
    expect(bodies).toEqual([{ briefing_enabled: false }, { weekly_digest_enabled: false }])
  })

  test('disables the channel switch while the briefing is off', () => {
    setup(me({ briefing_enabled: false }))

    expect(screen.getByRole('radio', { name: 'Email' })).toBeDisabled()
    expect(screen.getByRole('radio', { name: 'Both' })).toBeDisabled()
  })

  test('puts the saved choice back and says so when a save fails', async () => {
    server.use(
      http.put('/users/me/preferences', ({ response }) =>
        response.untyped(HttpResponse.json({ detail: 'boom' }, { status: 500 })),
      ),
      http.get('/users/me', ({ response }) => response(200).json(me())),
    )
    const { cached } = setup()

    await userEvent.click(screen.getByRole('radio', { name: 'Slack' }))

    expect(await screen.findByRole('alert')).toHaveTextContent('boom')
    await waitFor(() => expect(cached()?.briefing_channel).toBe('email'))
    expect(screen.getByRole('radio', { name: 'Email' })).toBeChecked()
  })

  test('"Send now" queues the briefing and says so', async () => {
    const calls: string[] = []
    server.use(
      http.post('/users/me/briefing/send', ({ request, response }) => {
        calls.push(new URL(request.url).pathname)
        return response(202).json({ queued: ['send_briefing_mail'] })
      }),
    )
    setup()

    await userEvent.click(screen.getByRole('button', { name: 'Send briefing now' }))

    expect(await screen.findByText('Queued')).toBeInTheDocument()
    expect(calls).toEqual(['/users/me/briefing/send'])
  })

  test('"Send now" for the digest is its own request, and works with the digest off', async () => {
    const calls: string[] = []
    server.use(
      http.post('/users/me/digest/send', ({ request, response }) => {
        calls.push(new URL(request.url).pathname)
        return response(202).json({ queued: ['send_weekly_digest'] })
      }),
    )
    setup(me({ weekly_digest_enabled: false }))

    await userEvent.click(screen.getByRole('button', { name: 'Send digest now' }))

    expect(await screen.findByText('Queued')).toBeInTheDocument()
    expect(calls).toEqual(['/users/me/digest/send'])
  })

  test('"Send now" says when it was just used', async () => {
    server.use(
      http.post('/users/me/briefing/send', ({ response }) =>
        response.untyped(HttpResponse.json({ detail: 'SEND_NOW_TOO_SOON' }, { status: 429 })),
      ),
    )
    setup()

    await userEvent.click(screen.getByRole('button', { name: 'Send briefing now' }))

    expect(await screen.findByRole('alert')).toHaveTextContent('Try again in a minute')
    expect(screen.queryByText('Queued')).not.toBeInTheDocument()
  })

  test('"Send now" passes on the general request limit as it is', async () => {
    server.use(
      http.post('/users/me/briefing/send', ({ response }) =>
        response.untyped(
          HttpResponse.json({ detail: 'Too many requests. Try again in 12 seconds.' }, { status: 429 }),
        ),
      ),
    )
    setup()

    await userEvent.click(screen.getByRole('button', { name: 'Send briefing now' }))

    expect(await screen.findByRole('alert')).toHaveTextContent('Try again in 12 seconds')
  })

  test('"Send now" says when mail is not set up', async () => {
    server.use(
      http.post('/users/me/digest/send', ({ response }) =>
        response.untyped(
          HttpResponse.json({ detail: 'MAIL_NOT_CONFIGURED: BREVO_API_KEY' }, { status: 409 }),
        ),
      ),
    )
    setup()

    await userEvent.click(screen.getByRole('button', { name: 'Send digest now' }))

    expect(await screen.findByRole('alert')).toHaveTextContent('Mail is not set up')
  })
})
