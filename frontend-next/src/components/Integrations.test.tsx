import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { HttpResponse } from 'msw'
import type { ReactNode } from 'react'
import { describe, expect, test, vi } from 'vitest'
import type { IntegrationRead } from '../api/types'
import { meQuery } from '../auth'
import { me } from '../test/fixtures'
import { withQueryClient } from '../test/query'
import { API_URL, http, server, testApi } from '../test/server'
import { Integrations } from './Integrations'

vi.mock('@tanstack/react-router', () => ({
  Link: ({ to, children }: { to: string; children: ReactNode }) => <a href={to}>{children}</a>,
}))

const ago = (seconds: number) => new Date(Date.now() - seconds * 1000).toISOString()

const integration = (key: IntegrationRead['key'], over: Partial<IntegrationRead> = {}): IntegrationRead => ({
  key,
  state: 'set_up',
  missing: [],
  last_ok_at: null,
  last_failed_at: null,
  last_error: null,
  testable: false,
  detail: null,
  pools: [],
  ...over,
})

const serve = (items: IntegrationRead[]) =>
  server.use(http.get('/admin/integrations', ({ response }) => response(200).json(items)))

function renderAs(is_superuser: boolean) {
  const api = testApi()
  const { queryClient, wrapper } = withQueryClient()
  queryClient.setQueryData(meQuery(api).queryKey, me({ is_superuser }))
  return render(<Integrations api={api} />, { wrapper })
}

const row = async (name: string) => (await screen.findByText(name)).closest('li') as HTMLElement

describe('Integrations', () => {
  test('names mail evaluation and what it is', async () => {
    serve([integration('mail_ai')])
    renderAs(true)

    expect(await row('Mail evaluation')).toHaveTextContent('Suggests changes from filed mails')
  })

  test('shows each state, what is missing and where, and what failed', async () => {
    serve([
      integration('mail', {
        state: 'not_set_up',
        missing: [
          { name: 'BREVO_API_KEY', where: 'worker' },
          { name: 'APP_URL', where: 'both' },
        ],
      }),
      integration('gmail', { detail: '2 accounts connected' }),
      integration('paperless', {
        state: 'failing',
        last_failed_at: ago(7_300),
        last_error: 'Paperless refused the token (401)',
      }),
      integration('slack', { state: 'unknown' }),
      integration('letter_pdf', { state: 'not_set_up', missing: [{ name: 'Account → Company', where: 'app' }] }),
      integration('worker', {
        pools: [{ pool: 'mail', queues: ['mail'], concurrency: 2, reported_at: ago(20), stale: false }],
      }),
    ])
    renderAs(true)

    const mail = await row('Mail sending')
    expect(within(mail).getByText('Not set up')).not.toHaveAttribute('data-tone')
    expect(mail).toHaveTextContent('Missing: BREVO_API_KEY in the worker, APP_URL')
    expect(await row('Gmail reading')).toHaveTextContent('2 accounts connected')
    const paperless = await row('Paperless')
    expect(within(paperless).getByText('Last call failed')).toHaveAttribute('data-tone', 'danger')
    expect(paperless).toHaveTextContent('2 hours ago: Paperless refused the token (401)')
    const slack = await row('Slack webhook')
    expect(within(slack).getByText('Unknown')).toHaveAttribute('data-tone', 'warning')
    expect(slack).toHaveTextContent('No worker has reported yet')
    expect(screen.getByRole('link', { name: 'Account → Company' })).toHaveAttribute('href', '/account/company')
    const worker = await row('Background worker')
    expect(within(worker).getByText('Set up')).toHaveAttribute('data-tone', 'success')
    expect(worker).toHaveTextContent(/mail · queues: mail · 2 slots · reported 2\d s ago/)
    expect(screen.queryByRole('button')).toBeNull()
  })

  test.each([
    ['works', { ok: true, error: null }, 'Works'],
    ['is refused', { ok: false, error: 'Paperless: no permission to add Tag' }, 'Paperless: no permission to add Tag'],
  ])('says when a test %s', async (_, result, text) => {
    serve([integration('paperless', { testable: true })])
    server.use(http.post('/admin/integrations/{key}/test', ({ response }) => response(200).json(result)))
    renderAs(true)

    await userEvent.click(await screen.findByRole('button', { name: 'Test Paperless' }))

    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent(text))
  })

  test('says when a test came too soon', async () => {
    serve([integration('mail', { testable: true })])
    server.use(
      http.post('/admin/integrations/{key}/test', ({ response }) =>
        response.untyped(HttpResponse.json({ detail: 'TEST_TOO_SOON' }, { status: 429 })),
      ),
    )
    renderAs(true)

    await userEvent.click(await screen.findByRole('button', { name: 'Test Mail sending' }))

    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('One test a minute'))
  })

  test('tests AI research with the admin’s own settings', async () => {
    serve([integration('research', { testable: true })])
    server.use(
      http.post('/research/settings/test', ({ response }) =>
        response(200).json({ llm: { ok: true, error: null }, search: { ok: false, error: 'Tavily refused the key' } }),
      ),
    )
    renderAs(true)

    await userEvent.click(await screen.findByRole('button', { name: 'Test AI research' }))

    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Tavily refused the key'))
  })

  test('shows nobody else a section, and asks the API nothing', async () => {
    const requests: string[] = []
    const record = ({ request }: { request: Request }) => requests.push(request.url)
    server.events.on('request:start', record)
    const { container } = renderAs(false)

    await new Promise((resolve) => setTimeout(resolve, 20))
    server.events.removeListener('request:start', record)
    expect(container).toBeEmptyDOMElement()
    expect(requests).toEqual([])
  })

  test('reports an API that answers with an error', async () => {
    server.use(http.untyped.get(`${API_URL}/admin/integrations`, () => new HttpResponse(null, { status: 500 })))
    renderAs(true)

    expect(await screen.findByRole('alert')).toHaveTextContent('Could not load')
  })
})
