import { HttpResponse } from 'msw'
import { describe, expect, test, vi } from 'vitest'
import { dealLettersQuery, downloadLetter, downloadLetterPdf, isSent, letterTitle, sendLetter, updateLetter } from './letters'
import * as download from './download'
import { letter } from './test/fixtures'
import { withQueryClient } from './test/query'
import { http, server, testApi } from './test/server'

describe('helpers', () => {
  test('a letter is sent once it has a sent date', () => {
    expect(isSent(letter())).toBe(false)
    expect(isSent(letter({ sent_on: '2026-12-21' }))).toBe(true)
  })

  test('a letter without a subject is untitled', () => {
    expect(letterTitle(letter({ subject: '  ' }))).toBe('Untitled letter')
    expect(letterTitle(letter())).toBe('Zweiter Blick')
  })
})

describe('requests', () => {
  test("a deal's letters are asked for by deal", async () => {
    let url = ''
    server.use(
      http.get('/letters/', ({ request }) => {
        url = request.url
        return HttpResponse.json({ items: [], total: 0, skip: 0, limit: 200 })
      }),
    )
    const { queryClient } = withQueryClient()
    await queryClient.fetchQuery(dealLettersQuery(testApi(), 'deal-1'))
    expect(Object.fromEntries(new URL(url).searchParams)).toEqual({ deal_id: 'deal-1', limit: '200' })
  })

  test('saving sends the version the form was opened from', async () => {
    const bodies: unknown[] = []
    server.use(
      http.patch('/letters/{letter_id}', async ({ request }) => {
        bodies.push(await request.json())
        return HttpResponse.json(letter({ version: 4 }))
      }),
    )
    await updateLetter(testApi(), 'letter-1', { subject: 'Neu' }, 3)
    expect(bodies).toEqual([{ subject: 'Neu', version: 3 }])
  })

  test('sending passes the date, the follow-up and the version on', async () => {
    const bodies: unknown[] = []
    server.use(
      http.post('/letters/{letter_id}/send', async ({ request }) => {
        bodies.push(await request.json())
        return HttpResponse.json(letter({ sent_on: '2026-12-21' }))
      }),
    )
    await sendLetter(testApi(), 'letter-1', { sent_on: '2026-12-21', follow_up_days: 10, version: 3 })
    expect(bodies).toEqual([{ sent_on: '2026-12-21', follow_up_days: 10, version: 3 }])
  })

  test('the download is saved under the name the API proposes', async () => {
    const save = vi.spyOn(download, 'saveBlob').mockImplementation(() => {})
    server.use(
      http.get('/letters/{letter_id}/markdown', () => {
        return new HttpResponse('---\n---\n', {
          headers: {
            'content-type': 'text/markdown; charset=utf-8',
            'content-disposition': 'attachment; filename="2026-12-20_foo_gmbh.md"',
          },
        })
      }),
    )
    await downloadLetter(testApi(), 'letter-1')
    expect(save).toHaveBeenCalledOnce()
    expect(save.mock.calls[0][1]).toBe('2026-12-20_foo_gmbh.md')
    save.mockRestore()
  })

  test('a failed download is an error, not an empty file', async () => {
    server.use(
      http.get('/letters/{letter_id}/markdown', ({ response }) =>
        response.untyped(HttpResponse.json({ detail: 'Letter not found' }, { status: 404 })),
      ),
    )
    await expect(downloadLetter(testApi(), 'letter-1')).rejects.toThrow('404')
  })

  test('the PDF is saved under the name the API proposes', async () => {
    const save = vi.spyOn(download, 'saveBlob').mockImplementation(() => {})
    server.use(
      http.get('/letters/{letter_id}/pdf', () => {
        return new HttpResponse('%PDF-1.7', {
          headers: {
            'content-type': 'application/pdf',
            'content-disposition': 'attachment; filename="2026-12-20_foo_gmbh.pdf"',
          },
        })
      }),
    )
    await downloadLetterPdf(testApi(), 'letter-1')
    expect(save).toHaveBeenCalledOnce()
    expect(save.mock.calls[0][1]).toBe('2026-12-20_foo_gmbh.pdf')
    save.mockRestore()
  })

  test('a refused PDF is an error with the API words, not an empty file', async () => {
    const save = vi.spyOn(download, 'saveBlob').mockImplementation(() => {})
    server.use(
      http.get('/letters/{letter_id}/pdf', ({ response }) =>
        response.untyped(
          HttpResponse.json({ detail: 'PDF download is not set up: an admin must fill in the company data under Account → Company' }, { status: 503 }),
        ),
      ),
    )
    await expect(downloadLetterPdf(testApi(), 'letter-1')).rejects.toThrow('Account → Company')
    expect(save).not.toHaveBeenCalled()
    save.mockRestore()
  })
})
