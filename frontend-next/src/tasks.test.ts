import { QueryClient } from '@tanstack/react-query'
import { describe, expect, test } from 'vitest'
import { formatDay } from './format'
import { invalidateTasks, isOverdue, recurrenceLabel, snoozeDays, tasksQuery } from './tasks'
import { http, server, testApi } from './test/server'

describe('recurrenceLabel', () => {
  const task = { recurrence_rule: null, recurrence_interval: 1, recurrence_until: null }

  test('a one-off task has none', () => {
    expect(recurrenceLabel(task, formatDay)).toBeNull()
  })

  test('every single period reads as the rule', () => {
    expect(recurrenceLabel({ ...task, recurrence_rule: 'weekly' }, formatDay)).toBe('Repeats weekly')
  })

  test('larger intervals and an end date', () => {
    expect(
      recurrenceLabel(
        { recurrence_rule: 'monthly', recurrence_interval: 2, recurrence_until: '2026-12-31' },
        formatDay,
      ),
    ).toBe('Repeats every 2 months until Dec 31, 2026')
  })
})

describe('isOverdue', () => {
  const now = Date.parse('2026-10-01T12:00:00Z')

  test('past due and not done', () => {
    expect(isOverdue({ done: false, due_date: '2026-09-30T21:59:00Z' }, now)).toBe(true)
  })

  test('due later today is not late yet', () => {
    expect(isOverdue({ done: false, due_date: '2026-10-01T21:59:00Z' }, now)).toBe(false)
  })

  test('done or undated is never overdue', () => {
    expect(isOverdue({ done: true, due_date: '2026-09-01T21:59:00Z' }, now)).toBe(false)
    expect(isOverdue({ done: false, due_date: null }, now)).toBe(false)
    expect(isOverdue({ done: false }, now)).toBe(false)
  })
})

// Local time is America/New_York (vite.config.ts).
describe('snoozeDays', () => {
  const at = (day: string, time = '12:00') => new Date(`${day}T${time}:00`)

  test('on a Monday, next Monday is a week away', () => {
    expect(snoozeDays(null, at('2026-10-05'))).toEqual({
      tomorrow: '2026-10-06',
      nextMonday: '2026-10-12',
      nextWeek: '2026-10-12',
    })
  })

  test('from a weekend, next Monday is the coming one', () => {
    expect(snoozeDays(null, at('2026-10-10')).nextMonday).toBe('2026-10-12')
    expect(snoozeDays(null, at('2026-10-11', '23:30')).nextMonday).toBe('2026-10-12')
  })

  test('across a year end', () => {
    expect(snoozeDays(null, at('2026-12-31'))).toEqual({
      tomorrow: '2027-01-01',
      nextMonday: '2027-01-04',
      nextWeek: '2027-01-07',
    })
  })

  test('+1 week counts from today for an overdue task', () => {
    expect(snoozeDays(at('2026-09-01', '23:59').toISOString(), at('2026-10-05')).nextWeek).toBe('2026-10-12')
  })

  test('+1 week counts from the due day for a future one, so it never comes forward', () => {
    expect(snoozeDays(at('2026-11-20', '23:59').toISOString(), at('2026-10-05')).nextWeek).toBe('2026-11-27')
  })

  test('a 25 hour day is still one day', () => {
    // Clocks go back on 1 November 2026.
    expect(snoozeDays(null, at('2026-11-01', '00:30')).tomorrow).toBe('2026-11-02')
  })

  test('a 23 hour day is still one day', () => {
    // Clocks go forward on 8 March 2026.
    expect(snoozeDays(null, at('2026-03-07', '23:30')).tomorrow).toBe('2026-03-08')
    expect(snoozeDays(null, at('2026-03-08', '23:30')).tomorrow).toBe('2026-03-09')
  })
})

describe('tasksQuery', () => {
  test('sends every picked tag and the sort', async () => {
    let seen: URLSearchParams | undefined
    server.use(
      http.get('/tasks/', ({ request, response }) => {
        seen = new URL(request.url).searchParams
        return response(200).json({ items: [], total: 0, skip: 0, limit: 25 })
      }),
    )
    await new QueryClient().fetchQuery(tasksQuery(testApi(), { tags: ['finance', 'q3'], sort: 'priority' }))
    expect(seen!.getAll('tag')).toEqual(['finance', 'q3'])
    expect(seen!.get('sort')).toBe('priority')
  })
})

test('a task write refetches the briefing, the nav count and the numbers', async () => {
  const queryClient = new QueryClient()
  const keys = [['briefing'], ['tasks', 'due-count'], ['metrics', 'quarter']]
  keys.forEach((key) => queryClient.setQueryData(key, 1))
  await invalidateTasks(queryClient)
  expect(keys.map((key) => queryClient.getQueryState(key)?.isInvalidated)).toEqual([true, true, true])
})
