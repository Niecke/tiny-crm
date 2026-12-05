import { describe, expect, test } from 'vitest'
import { feedUrl } from './calendarFeed'

describe('feedUrl', () => {
  const path = '/calendar/abc_DEF-123.ics'

  test('puts the path under a relative API base on this origin', () => {
    expect(feedUrl('/api', path, 'https://crm.example.com')).toBe('https://crm.example.com/api/calendar/abc_DEF-123.ics')
    expect(feedUrl('/api/', path, 'https://crm.example.com')).toBe('https://crm.example.com/api/calendar/abc_DEF-123.ics')
  })

  test('keeps an absolute API base as it is', () => {
    expect(feedUrl('http://localhost:8000', path, 'http://localhost:5173')).toBe('http://localhost:8000/calendar/abc_DEF-123.ics')
  })
})
