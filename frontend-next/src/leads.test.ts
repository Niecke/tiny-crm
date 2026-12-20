import { HttpResponse } from 'msw'
import { describe, expect, test } from 'vitest'
import { statusLabel, statusTone, verdictLabel, verdictTone, leadsQuery } from './leads'
import { withQueryClient } from './test/query'
import { http, server, testApi } from './test/server'

describe('labels and tones', () => {
  test('known values read as words, unknown ones as they are', () => {
    expect(verdictLabel('not_a_fit')).toBe('Not a fit')
    expect(statusLabel('dnc')).toBe('Do not contact')
    expect(verdictLabel('other')).toBe('other')
  })

  test('hot is loud, a missing verdict is quiet', () => {
    expect(verdictTone('hot')).toBe('danger')
    expect(verdictTone(null)).toBeUndefined()
    expect(statusTone('dnc')).toBe('danger')
    expect(statusTone('checked')).toBeUndefined()
  })
})

describe('leadsQuery', () => {
  test('the filters become the API query, and the page becomes an offset', async () => {
    let url = ''
    server.use(
      http.get('/leads/', ({ request }) => {
        url = request.url
        return HttpResponse.json({ items: [], total: 0, skip: 25, limit: 25 })
      }),
    )
    const { queryClient } = withQueryClient()
    await queryClient.fetchQuery(
      leadsQuery(testApi(), {
        q: 'foo',
        score: 8,
        verdict: 'hot',
        city: 'Wien',
        industry: 'IT',
        status: 'checked',
        page: 2,
      }),
    )
    const params = new URL(url).searchParams
    expect(Object.fromEntries(params)).toEqual({
      search: 'foo',
      min_score: '8',
      verdict: 'hot',
      city: 'Wien',
      industry: 'IT',
      status: 'checked',
      skip: '25',
      limit: '25',
    })
  })

  test('no filters sends only the paging', async () => {
    let url = ''
    server.use(
      http.get('/leads/', ({ request }) => {
        url = request.url
        return HttpResponse.json({ items: [], total: 0, skip: 0, limit: 25 })
      }),
    )
    const { queryClient } = withQueryClient()
    await queryClient.fetchQuery(leadsQuery(testApi(), {}))
    expect(Object.fromEntries(new URL(url).searchParams)).toEqual({
      skip: '0',
      limit: '25',
    })
  })
})
