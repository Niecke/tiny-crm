import { describe, expect, test } from 'vitest'
import type { DealRead, StageMoney } from './api/types'
import {
  bucketLabel,
  byCurrency,
  conversionRate,
  dealCount,
  dealsText,
  dealTotals,
  formatMedian,
  largest,
  moneyPair,
  percent,
  probabilitySources,
  rateText,
  share,
  totalsByCurrency,
  weeklySummary,
} from './metrics'

const row = (stage: StageMoney['stage'], currency: string, value: string, count = 1, open_ended = 0): StageMoney => ({
  stage,
  currency,
  value,
  count,
  open_ended,
})

describe('moneyPair', () => {
  test('says the open-ended deals beside the amount', () => {
    expect(moneyPair({ value: '48000.50', currency: 'EUR', open_ended: 2 })).toEqual({
      amount: '48,000.50 EUR',
      openEnded: '2 open-ended',
    })
  })

  test('says nothing extra when every deal has an amount', () => {
    expect(moneyPair({ value: '0.00', currency: 'USD', open_ended: 0 }).openEnded).toBeNull()
  })
})

describe('byCurrency', () => {
  test('keeps currencies apart and adds only counts', () => {
    const blocks = byCurrency([
      row('lead', 'EUR', '0.00', 1, 1),
      row('proposal', 'EUR', '48000.00', 3, 1),
      row('proposal', 'USD', '12000.00'),
    ])
    expect(blocks.map((b) => [b.currency, b.count, b.openEnded, b.rows.length])).toEqual([
      ['EUR', 4, 2, 2],
      ['USD', 1, 0, 1],
    ])
  })
})

describe('share and largest', () => {
  test('measure against the largest amount in the block, exactly', () => {
    const rows = [row('lead', 'EUR', '9400.00'), row('proposal', 'EUR', '48000.00'), row('negotiation', 'EUR', '0.10')]
    expect(largest(rows)).toBe('48000.00')
    expect(share('24000.00', '48000.00')).toBe(0.5)
    expect(share('0.1', '0.20')).toBe(0.5)
  })

  test('is zero against an empty block rather than NaN', () => {
    expect(share('0.00', '0.00')).toBe(0)
    expect(largest([])).toBe('0.00')
  })
})

describe('conversionRate', () => {
  test('rounds to a whole percent', () => {
    expect(conversionRate(3, 2)).toBe(67)
  })

  test('is no rate, not 0%, when nothing entered', () => {
    expect(conversionRate(0, 0)).toBeNull()
  })
})

describe('percent', () => {
  test('turns the API share into a whole percent', () => {
    expect(percent(0.4)).toBe(40)
    expect(percent(0.667)).toBe(67)
    expect(percent(0)).toBe(0)
  })

  test('is no rate, not 0%, when nothing was decided', () => {
    expect(percent(null)).toBeNull()
  })
})

describe('dealCount', () => {
  test('counts deals across currencies, where amounts could not be added', () => {
    const rows = [
      { currency: 'EUR', count: 3, value: '40000.00', open_ended: 1 },
      { currency: 'USD', count: 1, value: '5000.00', open_ended: 0 },
    ]
    expect(dealCount(rows)).toBe(4)
    expect(dealCount([])).toBe(0)
    expect(dealsText(1)).toBe('1 deal')
    expect(dealsText(4)).toBe('4 deals')
  })
})

describe('formatMedian', () => {
  test('shows whole days plainly and halves with one decimal', () => {
    expect(formatMedian(10)).toBe('10 d')
    expect(formatMedian(6.5)).toBe('6.5 d')
    expect(formatMedian(null)).toBe('–')
  })
})

describe('totalsByCurrency', () => {
  test('adds exactly, per currency, and keeps the open-ended count', () => {
    const totals = totalsByCurrency([
      row('lead', 'EUR', '0.10', 2, 1),
      row('proposal', 'EUR', '0.20', 1, 0),
      row('proposal', 'USD', '12000.00', 1, 0),
      row('negotiation', 'EUR', '999999999999.99', 1, 0),
    ])
    expect(totals).toEqual([
      { currency: 'EUR', value: '1000000000000.29', count: 4, open_ended: 1 },
      { currency: 'USD', value: '12000.00', count: 1, open_ended: 0 },
    ])
  })

  test('is empty for an empty pipeline', () => {
    expect(totalsByCurrency([])).toEqual([])
  })
})

describe('weeklySummary', () => {
  test('averages the complete weeks only', () => {
    const summary = weeklySummary([
      { start: '2026-08-17', count: 2, complete: true },
      { start: '2026-08-24', count: 1, complete: true },
      { start: '2026-08-31', count: 0, complete: false },
    ])
    expect(summary.current?.count).toBe(0)
    expect(summary.previous?.start).toBe('2026-08-24')
    expect(summary.average).toBe(1.5)
  })

  test('has no average without a complete week', () => {
    expect(weeklySummary([{ start: '2026-08-31', count: 3, complete: false }]).average).toBeNull()
  })
})

describe('probabilitySources', () => {
  test('says how many deals carry a typed estimate and how many the stage default', () => {
    expect(probabilitySources({ typed: 2, defaulted: 5 })).toBe('2 typed · 5 stage default')
  })
})

describe('rateText', () => {
  test('says both counts beside the percentage', () => {
    expect(rateText({ rate: 0.25, advanced: 3, out_of: 12 })).toBe('25% · 3 of 12')
  })

  test('is a dash, not 0%, when there was nothing to divide by', () => {
    expect(rateText({ rate: null, advanced: 0, out_of: 0 })).toBe('– · 0 of 0')
  })

  test('is 0% when something was out and nothing came of it', () => {
    expect(rateText({ rate: 0, advanced: 0, out_of: 4 })).toBe('0% · 0 of 4')
  })
})

describe('bucketLabel', () => {
  test('names the four kinds of bucket', () => {
    expect(bucketLabel({ kind: 'overdue', month: null })).toBe('Overdue')
    expect(bucketLabel({ kind: 'month', month: '2027-01-01' })).toBe(
      new Date(2027, 0, 1).toLocaleDateString(undefined, { month: 'short', year: 'numeric' }),
    )
    expect(bucketLabel({ kind: 'later', month: null })).toBe('Later')
    expect(bucketLabel({ kind: 'no_date', month: null })).toBe('No date')
  })
})

describe('dealTotals', () => {
  const priced = (currency: string, expected_value: string | null) => ({ currency, expected_value }) as DealRead

  test('adds exactly, keeps currencies apart and counts open-ended deals', () => {
    expect(
      dealTotals([priced('USD', '5'), priced('EUR', '0.10'), priced('EUR', '0.20'), priced('EUR', null)]),
    ).toEqual([
      { currency: 'EUR', value: '0.30', count: 3, open_ended: 1 },
      { currency: 'USD', value: '5.00', count: 1, open_ended: 0 },
    ])
  })

  test('has nothing to say about no deals', () => {
    expect(dealTotals([])).toEqual([])
  })
})
