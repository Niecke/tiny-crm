import { createMemoryHistory, createRootRoute, createRouter, RouterProvider } from '@tanstack/react-router'
import { render, screen, waitFor } from '@testing-library/react'
import { useState } from 'react'
import { describe, expect, test } from 'vitest'
import type { DealRead } from '../api/types'
import { deal } from '../test/fixtures'
import { DealBoard } from './DealBoard'

const priced = (id: string, currency: string, expected_value: string | null): DealRead =>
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
      priced('1', 'EUR', '30000.00'),
      priced('2', 'EUR', '18000.50'),
      priced('3', 'EUR', null),
      priced('4', 'USD', '12000.00'),
    ])

    expect(heading('Proposal')).toBe('Proposal 448,000.50 EUR · 1 open-ended12,000.00 USD')
  })

  test('show only the count on an empty column', async () => {
    await show([])

    expect(heading('Lead')).toBe('Lead 0')
  })
})

describe('DealBoard', () => {
  test('ungreys a card once its move is no longer pending, with the deal unchanged', async () => {
    const deals = [deal({ stage: 'won' })]
    let settle!: (pendingId?: string) => void
    function Board() {
      const [pendingId, setPendingId] = useState<string | undefined>(undefined)
      settle = setPendingId
      return <DealBoard deals={deals} columns={['won']} onMove={() => {}} pendingId={pendingId} />
    }
    const router = createRouter({
      routeTree: createRootRoute({ component: Board }),
      history: createMemoryHistory(),
    })
    render(<RouterProvider router={router as never} />)
    const card = () => screen.getByRole('row', { name: deals[0].title })
    await screen.findByRole('row', { name: deals[0].title })

    settle(deals[0].id)
    await waitFor(() => expect(card()).toHaveAttribute('data-pending'))
    settle(undefined)
    await waitFor(() => expect(card()).not.toHaveAttribute('data-pending'))
  })
})
