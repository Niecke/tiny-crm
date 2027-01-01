import { render, screen, within } from '@testing-library/react'
import { describe, expect, test } from 'vitest'
import type { ForecastBucket } from '../api/types'
import { bucketLabel } from '../metrics'
import { ForecastPanel } from './ForecastPanel'

const bucket = (
  kind: ForecastBucket['kind'],
  month: string | null = null,
  overrides: Partial<ForecastBucket> = {},
): ForecastBucket => ({ kind, month, count: 0, value: '0.00', open_ended: 0, weighted: '0.00', ...overrides })

const january = bucket('month', '2027-01-01', { count: 3, value: '12000.00', weighted: '4800.50', open_ended: 1 })
const buckets = [bucket('overdue'), january, bucket('later'), bucket('no_date')]

const rows = (name: string) =>
  within(screen.getByRole('table', { name }))
    .getAllByRole('row')
    .slice(1)
    .map((row) => row.textContent)

describe('ForecastPanel', () => {
  test('shows one table per currency, in the order sent, with both amounts and the open-ended deals', () => {
    render(
      <ForecastPanel
        forecast={[
          { currency: 'EUR', buckets },
          { currency: 'USD', buckets: [bucket('overdue', null, { count: 1, value: '300.00', weighted: '30.00' })] },
        ]}
      />,
    )

    expect(rows('EUR')).toEqual([
      'Overdue00.000.00',
      `${bucketLabel(january)}1 open-ended312,000.004,800.50`,
      'Later00.000.00',
      'No date00.000.00',
    ])
    expect(rows('USD')).toEqual(['Overdue1300.0030.00'])
  })

  test('says there are no deals in play', () => {
    render(<ForecastPanel forecast={[]} />)

    expect(screen.getByText('No deals in play.')).toBeInTheDocument()
    expect(screen.queryByRole('table')).not.toBeInTheDocument()
  })
})
