import { describe, expect, test } from 'vitest'
import { intervalOptions, isReactivation, reasonText } from './keepInTouch'
import { keepInTouchRow } from './test/fixtures'

describe('intervalOptions', () => {
  test('offers Off and the four presets', () => {
    expect(intervalOptions(null).map((o) => o.label)).toEqual(['Off', '30 days', '90 days', '180 days', '365 days'])
  })

  test('keeps an interval that is not a preset, in order, so saving does not lose it', () => {
    const options = intervalOptions(45)
    expect(options.map((o) => o.value)).toEqual(['', '30', '45', '90', '180', '365'])
    expect(options.find((o) => o.value === '45')?.label).toBe('45 days')
  })

  test('does not repeat a preset', () => {
    expect(intervalOptions(90)).toHaveLength(5)
  })
})

describe('reasonText', () => {
  test('says how long the interval is', () => {
    expect(reasonText(keepInTouchRow(), 'interval')).toBe('No contact for 90 days')
  })

  test('names the lost deal and the finished project', () => {
    const row = keepInTouchRow({
      reasons: ['revisit_deal', 'completed_project'],
      lost_deal: { id: 'd', title: 'Framework', lost_category: 'timing', revisit_at: '2026-08-01' },
      project: { id: 'p', name: 'Portal', end_date: '2026-01-31' },
    })
    expect(reasonText(row, 'revisit_deal')).toBe('Lost deal “Framework” is due for a second look')
    expect(reasonText(row, 'completed_project')).toBe('Project “Portal” ended and it has gone quiet')
  })
})

describe('isReactivation', () => {
  test('an interval alone is not one; a lost deal or a project is', () => {
    expect(isReactivation(keepInTouchRow())).toBe(false)
    expect(isReactivation(keepInTouchRow({ reasons: ['interval', 'revisit_deal'] }))).toBe(true)
    expect(isReactivation(keepInTouchRow({ reasons: ['completed_project'] }))).toBe(true)
  })
})
