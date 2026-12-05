import { QueryClient } from '@tanstack/react-query'
import { describe, expect, test } from 'vitest'
import { contactsQuery, freelancerAnswer, labelOf, sourceOptions } from './contacts'
import { http, server, testApi } from './test/server'

describe('labelOf', () => {
  test('labels a known value, passes an unknown one through, blanks a missing one', () => {
    expect(labelOf(sourceOptions, 'job_board')).toBe('Job board')
    expect(labelOf(sourceOptions, 'carrier_pigeon')).toBe('carrier_pigeon')
    expect(labelOf(sourceOptions, null)).toBe('')
  })
})

describe('freelancerAnswer', () => {
  test('three answers, and "never asked" stands out', () => {
    expect(freelancerAnswer(true)).toEqual({ label: 'Works with freelancers', tone: 'success' })
    expect(freelancerAnswer(false)).toEqual({ label: 'Does not use freelancers' })
    expect(freelancerAnswer(null)).toEqual({ label: 'Never asked about freelancers', tone: 'accent' })
    expect(freelancerAnswer(undefined)).toEqual(freelancerAnswer(null))
  })
})

describe('contactsQuery', () => {
  const capture = () => {
    const seen: { params?: URLSearchParams } = {}
    server.use(
      http.get('/contacts/', ({ request, response }) => {
        seen.params = new URL(request.url).searchParams
        return response(200).json({ items: [], total: 0, skip: 0, limit: 25 })
      }),
    )
    return seen
  }

  test('sends every picked tag and the sort', async () => {
    const seen = capture()
    await new QueryClient().fetchQuery(contactsQuery(testApi(), { tags: ['vip', 'berlin'], sort: 'last_contact' }))
    expect(seen.params!.getAll('tag')).toEqual(['vip', 'berlin'])
    expect(seen.params!.get('sort')).toBe('last_contact')
  })

  test('leaves both out when nothing is picked', async () => {
    const seen = capture()
    await new QueryClient().fetchQuery(contactsQuery(testApi(), { tags: [] }))
    expect(seen.params!.has('tag')).toBe(false)
    expect(seen.params!.has('sort')).toBe(false)
  })

  test('the tags and the sort are part of the cache key', () => {
    const key = (f: Parameters<typeof contactsQuery>[1]) => JSON.stringify(contactsQuery(testApi(), f).queryKey)
    expect(key({ tags: ['vip'] })).not.toBe(key({}))
    expect(key({ sort: 'last_contact' })).not.toBe(key({}))
  })
})
