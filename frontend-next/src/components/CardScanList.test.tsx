import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { HttpResponse } from 'msw'
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest'
import type { CardScanListItem } from '../api/types'
import { SCAN_POLL_MS } from '../businessCards'
import { withQueryClient } from '../test/query'
import { http, server, testApi } from '../test/server'
import { CardScanList } from './CardScanList'

const scan = (id: string, over: Partial<CardScanListItem> = {}): CardScanListItem => ({
  id,
  status: 'pending',
  error: null,
  created_at: new Date().toISOString(),
  contact_name: null,
  organization_name: null,
  ...over,
})

// Serves the list as `current()` says it is now, counting the requests.
function serve(current: () => CardScanListItem[]) {
  const calls = { list: 0 }
  server.use(
    http.get('/business-cards/scans', ({ response }) => {
      calls.list += 1
      return response(200).json(current())
    }),
  )
  return calls
}

function renderList(photos: (id: string) => { front: File; back: File | null } | null = () => null) {
  const actions = { onReview: vi.fn(), onDiscarded: vi.fn(), onRetried: vi.fn() }
  const { wrapper } = withQueryClient()
  const view = render(<CardScanList api={testApi()} photos={photos} {...actions} />, { wrapper })
  return { ...view, ...actions }
}

const row = (text: string | RegExp) => within(screen.getByText(text).closest('li') as HTMLElement)

beforeEach(() => {
  // jsdom has no object URLs; shrinkPhoto then sends the file as it is.
  URL.createObjectURL = vi.fn(() => 'blob:test')
  URL.revokeObjectURL = vi.fn()
})
afterEach(() => {
  vi.useRealTimers()
})

describe('CardScanList', () => {
  test('is hidden when there are no scans', async () => {
    const calls = serve(() => [])
    const { container } = renderList()

    await waitFor(() => expect(calls.list).toBe(1))
    expect(container).toBeEmptyDOMElement()
  })

  test('shows each state', async () => {
    serve(() => [
      scan('a'),
      scan('b', { status: 'reading' }),
      scan('c', { status: 'ready', contact_name: 'Ada Lovelace', organization_name: 'ACME GmbH' }),
      scan('d', { status: 'failed', error: 'The card reader declined to read these photos.' }),
    ])
    renderList()

    expect(await screen.findAllByText('Reading…')).toHaveLength(2)
    expect(row('Ada Lovelace · ACME GmbH').getByRole('button', { name: 'Review' })).toBeInTheDocument()
    const failed = row(/declined to read/)
    expect(failed.getByText(/Take a new photo/)).toBeInTheDocument()
    expect(failed.queryByRole('button', { name: 'Try again' })).toBeNull()
  })

  test('polls while a card is being read, and stops once none is', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    let status: CardScanListItem['status'] = 'reading'
    const calls = serve(() => [scan('a', { status, contact_name: 'Ada' })])
    renderList()
    await screen.findByText('Reading…')

    status = 'ready'
    await vi.advanceTimersByTimeAsync(SCAN_POLL_MS)
    await screen.findByRole('button', { name: 'Review' })
    const settled = calls.list
    await vi.advanceTimersByTimeAsync(SCAN_POLL_MS * 3)
    expect(calls.list).toBe(settled)
  })

  test('opens a ready scan for review', async () => {
    serve(() => [scan('c', { status: 'ready', contact_name: 'Ada' })])
    const { onReview } = renderList()

    await userEvent.click(await screen.findByRole('button', { name: 'Review' }))
    expect(onReview).toHaveBeenCalledWith('c')
  })

  test('discards a scan', async () => {
    let scans = [scan('c', { status: 'ready', contact_name: 'Ada' })]
    serve(() => scans)
    server.use(
      http.delete('/business-cards/scans/{scan_id}', () => {
        scans = []
        return new HttpResponse(null, { status: 204 }) as never
      }),
    )
    const { onDiscarded, container } = renderList()

    await userEvent.click(await screen.findByRole('button', { name: 'Discard' }))
    await waitFor(() => expect(container).toBeEmptyDOMElement())
    expect(onDiscarded).toHaveBeenCalledWith('c')
  })

  test('tries a failed scan again with the photos still held', async () => {
    let scans = [scan('d', { status: 'failed', error: 'Busy.' })]
    serve(() => scans)
    const requests: string[] = []
    server.use(
      http.post('/business-cards/scan', ({ response }) => {
        requests.push('upload')
        scans = [scan('e'), ...scans]
        return response(202).json({ id: 'e', status: 'pending', created_at: new Date().toISOString() })
      }),
      http.delete('/business-cards/scans/{scan_id}', ({ params }) => {
        requests.push(`delete ${params.scan_id}`)
        scans = scans.filter((s) => s.id !== params.scan_id)
        return new HttpResponse(null, { status: 204 }) as never
      }),
    )
    const front = new File(['x'], 'front.jpg', { type: 'image/jpeg' })
    const { onRetried } = renderList(() => ({ front, back: null }))

    await userEvent.click(await screen.findByRole('button', { name: 'Try again' }))
    await screen.findByText('Reading…')
    await waitFor(() => expect(screen.queryByText('Busy.')).toBeNull())
    expect(requests).toEqual(['upload', 'delete d'])
    expect(onRetried).toHaveBeenCalledWith('d', 'e', { front: expect.any(Blob), back: null })
  })
})
