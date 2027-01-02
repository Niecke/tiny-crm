import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, test, vi } from 'vitest'
import type { components } from '../api/schema'
import { withQueryClient } from '../test/query'
import { http, server, testApi } from '../test/server'
import { GoogleSyncCard } from './GoogleSyncCard'

vi.mock('@tanstack/react-router', () => ({
  useRouteContext: () => ({ api: testApi() }),
}))

type GoogleStatus = components['schemas']['GoogleStatus']
type Mail = NonNullable<GoogleStatus['mail']>

const off: Mail = { enabled: false, last_synced_at: null, last_error: null, backfill_pending: 0, ai_evaluation: false }
const on: Mail = { ...off, enabled: true }

const status = (mail: Mail, over: Partial<GoogleStatus> = {}): GoogleStatus => ({
  configured: true,
  connected: true,
  email: 'me@gmail.example',
  label: 'tinyCRM',
  last_synced_at: null,
  last_error: null,
  conflict_count: 0,
  matching_confirmed: true,
  mail,
  mail_sending: false,
  ...over,
})

const assign = vi.fn()

function setup(initial: GoogleStatus, sendAsked: (string | null)[] = []) {
  let current = initial
  const asked: (string | null)[] = []
  server.use(
    http.get('/google/status', ({ response }) => response(200).json(current)),
    http.get('/google/connect', ({ request, response }) => {
      const query = new URL(request.url).searchParams
      asked.push(query.get('mail'))
      sendAsked.push(query.get('send'))
      return response(200).json({ authorization_url: 'https://accounts.google.example/auth' })
    }),
    http.delete('/google/sending', ({ response }) => {
      current = status(off)
      return response(204).empty()
    }),
    http.delete('/google/mail', ({ response }) => {
      current = status(off)
      return response(204).empty()
    }),
  )
  const { wrapper } = withQueryClient()
  render(<GoogleSyncCard />, { wrapper })
  return asked
}

describe('GoogleSyncCard, mail', () => {
  beforeEach(() => {
    assign.mockClear()
    vi.stubGlobal('location', { ...window.location, assign })
    return () => vi.unstubAllGlobals()
  })

  test('offers only the connection while Google is not connected', async () => {
    const asked = setup(status(off, { connected: false, email: null }))

    await userEvent.click(await screen.findByRole('button', { name: 'Connect Google' }))

    await waitFor(() => expect(assign).toHaveBeenCalledOnce())
    expect(asked).toEqual(['false'])
    expect(screen.queryByRole('button', { name: 'Turn on mail reading' })).toBeNull()
  })

  test.each([
    ['off', off],
    ['on', on],
  ])('says that an AI reads new mail when the server has it on, with reading %s', async (_, mail) => {
    setup(status({ ...mail, ai_evaluation: true }))

    expect(await screen.findByText(/An AI service set up by the operator/)).toBeInTheDocument()
  })

  test('says nothing about an AI when the server has it off', async () => {
    setup(status(on))

    await screen.findByRole('button', { name: 'Turn off mail reading' })
    expect(screen.queryByText(/AI service/)).toBeNull()
  })

  test('says what is read, and goes to Google to turn it on', async () => {
    const asked = setup(status(off))

    expect(await screen.findByText(/mail with anyone else is not stored/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Turn on mail reading' }))

    await waitFor(() => expect(assign).toHaveBeenCalledWith('https://accounts.google.example/auth'))
    expect(asked).toEqual(['true'])
  })

  test('says when it has not run yet', async () => {
    setup(status(on))

    expect(await screen.findByText('Not yet, runs every 15 minutes')).toBeInTheDocument()
    expect(screen.queryByText('Earlier mail')).toBeNull()
  })

  test('shows the back-fill and the last error', async () => {
    setup(status({ ...on, last_synced_at: '2026-12-01T10:00:00Z', last_error: 'Google answered HTTP 500', backfill_pending: 3 }))

    expect(await screen.findByText('3 addresses to go')).toBeInTheDocument()
    expect(screen.getByRole('alert')).toHaveTextContent('Google answered HTTP 500')
    expect(screen.queryByText('Not yet, runs every 15 minutes')).toBeNull()
  })

  test('turns off only after a confirmation', async () => {
    setup(status(on))

    await userEvent.click(await screen.findByRole('button', { name: 'Turn off mail reading' }))
    const dialog = await screen.findByRole('dialog')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Turn off' }))

    expect(await screen.findByRole('button', { name: 'Turn on mail reading' })).toBeInTheDocument()
  })
})

describe('GoogleSyncCard, sending', () => {
  beforeEach(() => {
    assign.mockClear()
    vi.stubGlobal('location', { ...window.location, assign })
    return () => vi.unstubAllGlobals()
  })

  test('goes to Google for the permission to send, not to read', async () => {
    const send: (string | null)[] = []
    const mail = setup(status(off), send)

    await userEvent.click(await screen.findByRole('button', { name: 'Turn on sending' }))

    await waitFor(() => expect(assign).toHaveBeenCalledOnce())
    expect(send).toEqual(['true'])
    expect(mail).toEqual(['false'])
  })

  test('says which address sends, and turns off', async () => {
    setup(status(off, { mail_sending: true }))

    expect(await screen.findByText(/Mail is sent as/)).toHaveTextContent('me@gmail.example')
    await userEvent.click(screen.getByRole('button', { name: 'Turn off sending' }))

    expect(await screen.findByRole('button', { name: 'Turn on sending' })).toBeInTheDocument()
  })
})
