import { render, screen, within } from '@testing-library/react'
import { describe, expect, test } from 'vitest'
import type { OutcomeMetrics } from '../api/types'
import { OutcomeBreakdown } from './OutcomeBreakdown'

const outcomes = (overrides: Partial<OutcomeMetrics> = {}): OutcomeMetrics => ({
  won: [],
  lost: [],
  win_rate_by_count: null,
  win_rate_by_value: [],
  lost_reasons: [],
  by_source: [],
  ...overrides,
})

const rows = (name: string) =>
  within(screen.getByRole('list', { name }))
    .getAllByRole('listitem')
    .map((li) => li.textContent)

describe('OutcomeBreakdown', () => {
  test('says nothing was decided rather than showing 0%', () => {
    render(<OutcomeBreakdown outcomes={outcomes()} period="This quarter" />)

    expect(screen.getByText('Nothing lost this quarter.')).toBeInTheDocument()
    expect(screen.getByText('Nothing decided this quarter.')).toBeInTheDocument()
    expect(screen.queryByText(/%/)).not.toBeInTheDocument()
  })

  test('labels the reasons, in the order sent', () => {
    render(
      <OutcomeBreakdown
        outcomes={outcomes({
          lost_reasons: [
            { category: 'no_response', count: 2 },
            { category: null, count: 1 },
          ],
        })}
        period="This quarter"
      />,
    )

    expect(rows('Why deals were lost')).toEqual(['No response2 deals', 'Not recorded1 deal'])
  })

  test('keeps currencies apart and says what has no amount', () => {
    render(
      <OutcomeBreakdown
        outcomes={outcomes({
          by_source: [
            {
              source: 'job_board',
              won: 3,
              lost: 1,
              win_rate: 0.75,
              won_value: [
                { currency: 'EUR', count: 2, value: '1000.00', open_ended: 1 },
                { currency: 'USD', count: 1, value: '300.00', open_ended: 0 },
              ],
            },
            { source: null, won: 0, lost: 2, win_rate: 0, won_value: [] },
          ],
        })}
        period="This quarter"
      />,
    )

    expect(rows('By source')).toEqual([
      'Job boardwon 3 of 4 · 75% · 1,000.00 EUR · 1 open-ended · 300.00 USD',
      'Not recordedwon 0 of 2 · 0%',
    ])
  })
})
