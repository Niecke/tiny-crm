import { createMemoryHistory, createRootRoute, createRouter, RouterProvider } from '@tanstack/react-router'
import { render, screen, waitFor } from '@testing-library/react'
import { useState } from 'react'
import { describe, expect, test } from 'vitest'
import { deal } from '../test/fixtures'
import { DealBoard } from './DealBoard'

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
