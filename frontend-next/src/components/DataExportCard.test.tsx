import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { HttpResponse } from 'msw'
import { beforeEach, describe, expect, test, vi } from 'vitest'
import { saveBlob } from '../download'
import { http, server, testApi } from '../test/server'
import { DataExportCard } from './DataExportCard'

vi.mock('../download', () => ({ saveBlob: vi.fn() }))

describe('DataExportCard', () => {
  beforeEach(() => vi.mocked(saveBlob).mockClear())

  test('downloads the whole export as a dated ZIP', async () => {
    const calls: string[] = []
    server.use(
      http.get('/users/me/export', ({ request, response }) => {
        calls.push(new URL(request.url).pathname)
        return response.untyped(
          // A string body: jsdom's Blob cannot be streamed into a Response.
          new HttpResponse('PK', { headers: { 'Content-Type': 'application/zip' } }),
        )
      }),
    )
    render(<DataExportCard api={testApi()} />)

    await userEvent.click(screen.getByRole('button', { name: 'Export all data' }))

    await waitFor(() => expect(saveBlob).toHaveBeenCalledOnce())
    expect(calls).toEqual(['/users/me/export'])
    const [blob, filename] = vi.mocked(saveBlob).mock.calls[0]
    expect(blob).toMatchObject({ size: 2, type: 'application/zip' })
    expect(filename).toMatch(/^tinycrm-export-\d{4}-\d{2}-\d{2}\.zip$/)
  })

  test('says so when the export fails', async () => {
    server.use(
      http.get('/users/me/export', ({ response }) =>
        response.untyped(HttpResponse.json({ detail: 'Storage unavailable' }, { status: 502 })),
      ),
    )
    render(<DataExportCard api={testApi()} />)

    await userEvent.click(screen.getByRole('button', { name: 'Export all data' }))

    expect(await screen.findByText(/Storage unavailable/)).toBeInTheDocument()
    expect(saveBlob).not.toHaveBeenCalled()
  })
})
