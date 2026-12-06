import { render, screen } from '@testing-library/react'
import { describe, expect, test } from 'vitest'
import { WeightedPipeline } from './WeightedPipeline'

describe('WeightedPipeline', () => {
  test('shows each currency with how many deals were typed or defaulted', () => {
    render(
      <ul>
        <WeightedPipeline
          weighted={[
            { currency: 'EUR', count: 3, value: '4246.91', open_ended: 1, typed: 1, defaulted: 2 },
            { currency: 'USD', count: 1, value: '6000.00', open_ended: 0, typed: 0, defaulted: 1 },
          ]}
        />
      </ul>,
    )
    const row = screen.getByRole('listitem')
    expect(row).toHaveTextContent('Weighted pipeline (typed or stage default)')
    expect(row).toHaveTextContent('4,246.91 EUR · 1 open-ended · 1 typed · 2 stage default')
    expect(row).toHaveTextContent('6,000.00 USD · 0 typed · 1 stage default')
  })

  test('says nothing is in play rather than showing a zero', () => {
    render(
      <ul>
        <WeightedPipeline weighted={[]} />
      </ul>,
    )
    expect(screen.getByRole('listitem')).toHaveTextContent('nothing')
  })
})
