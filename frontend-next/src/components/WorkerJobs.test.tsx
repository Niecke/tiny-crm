import { render, screen, within } from '@testing-library/react'
import { HttpResponse } from 'msw'
import { describe, expect, test } from 'vitest'
import { meQuery } from '../auth'
import { me } from '../test/fixtures'
import { withQueryClient } from '../test/query'
import { API_URL, http, server, testApi } from '../test/server'
import { WorkerJobs } from './WorkerJobs'

const ago = (seconds: number) => new Date(Date.now() - seconds * 1000).toISOString()

function serve(workers: { id: number; last_heartbeat: string; stale: boolean }[]) {
  server.use(
    http.get('/admin/jobs/summary', ({ response }) =>
      response(200).json({
        queues: [{ queue: 'mail', todo: 3, doing: 1, failed: 2, succeeded: 14, oldest_todo_age_seconds: 300 }],
        workers,
      }),
    ),
    http.get('/admin/jobs', ({ response }) =>
      response(200).json([
        { id: 42, task_name: 'send_password_mail', queue: 'mail', attempts: 5, finished_at: ago(7_200) },
      ]),
    ),
  )
}

function renderAs(is_superuser: boolean) {
  const api = testApi()
  const { queryClient, wrapper } = withQueryClient()
  queryClient.setQueryData(meQuery(api).queryKey, me({ is_superuser }))
  return render(<WorkerJobs api={api} />, { wrapper })
}

describe('WorkerJobs', () => {
  test('shows a superuser the workers, the queues and what failed', async () => {
    serve([
      { id: 7, last_heartbeat: ago(5), stale: false },
      { id: 8, last_heartbeat: ago(600), stale: true },
    ])
    renderAs(true)

    const stale = (await screen.findByText('Worker 8')).closest('li') as HTMLElement
    expect(within(stale).getByText('stale')).toBeInTheDocument()
    expect(within(screen.getByText('Worker 7').closest('li') as HTMLElement).queryByText('stale')).toBeNull()
    expect(screen.queryByText('No worker running')).toBeNull()

    const queue = screen.getByText('3 todo').closest('li') as HTMLElement
    expect(queue).toHaveTextContent('mail')
    expect(queue).toHaveTextContent('2 failed')
    expect(queue).toHaveTextContent('14 succeeded in 24 h')
    expect(queue).toHaveTextContent('oldest waiting: 5 min')

    const table = await screen.findByRole('table', { name: 'Failed jobs' })
    const row = within(table).getByText('send_password_mail').closest('tr') as HTMLElement
    expect(row).toHaveTextContent('42')
  })

  test.each([
    ['there is no worker', []],
    ['every worker is stale', [{ id: 8, last_heartbeat: ago(600), stale: true }]],
  ])('says no worker is running when %s', async (_, workers) => {
    serve(workers)
    renderAs(true)

    expect(await screen.findByText('No worker running')).toHaveAttribute('data-tone', 'danger')
  })

  test('counts a heartbeat under a minute old in seconds', async () => {
    serve([{ id: 8, last_heartbeat: ago(45), stale: true }])
    renderAs(true)

    const row = (await screen.findByText('Worker 8')).closest('li') as HTMLElement
    expect(row).toHaveTextContent(/last seen 4[5-9] s ago/)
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
    server.use(
      http.untyped.get(`${API_URL}/admin/jobs/summary`, () => HttpResponse.json({ detail: 'boom' }, { status: 500 })),
      http.untyped.get(`${API_URL}/admin/jobs`, () => HttpResponse.json({ detail: 'boom' }, { status: 500 })),
    )
    renderAs(true)

    expect(await screen.findByRole('alert')).toHaveTextContent('Could not load')
  })
})
