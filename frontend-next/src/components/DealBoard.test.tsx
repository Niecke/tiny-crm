import { createMemoryHistory, createRootRoute, createRouter, RouterProvider } from '@tanstack/react-router'
import { render, screen } from '@testing-library/react'
import { describe, expect, test } from 'vitest'
import type { DealRead } from '../api/types'
import { DealBoard } from './DealBoard'

const deal = (id: string, currency: string, expected_value: string | null): DealRead =>
  ({ id, title: `Deal ${id}`, stage: 'proposal', deal_kind: 'direct', currency, expected_value }) as DealRead

// The cards link into the app, so the board needs a router around it.
async function show(deals: DealRead[]) {
  const router = createRouter({
    routeTree: createRootRoute({
      component: () => <DealBoard deals={deals} columns={['lead', 'proposal']} onMove={() => {}} />,
    }),
    history: createMemoryHistory(),
  })
  render(<RouterProvider router={router as never} />)
  await screen.findByRole('region', { name: 'Pipeline board' })
}

const heading = (stage: string) => screen.getByRole('heading', { name: new RegExp(`^${stage}`) }).textContent

describe('DealBoard column headers', () => {
  test('show the count and the sum, currencies apart, open-ended deals named', async () => {
    await show([
      deal('1', 'EUR', '30000.00'),
      deal('2', 'EUR', '18000.50'),
      deal('3', 'EUR', null),
      deal('4', 'USD', '12000.00'),
    ])

    expect(heading('Proposal')).toBe('Proposal 448,000.50 EUR · 1 open-ended12,000.00 USD')
  })

  test('show only the count on an empty column', async () => {
    await show([])

    expect(heading('Lead')).toBe('Lead 0')
  })
})
