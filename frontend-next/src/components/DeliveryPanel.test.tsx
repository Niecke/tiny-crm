import { createMemoryHistory, createRootRoute, createRouter, RouterProvider } from '@tanstack/react-router'
import { render, screen } from '@testing-library/react'
import { describe, expect, test } from 'vitest'
import type { DeliveryMetrics } from '../api/types'
import { DeliveryPanel } from './DeliveryPanel'

const nothing = { projects: 0, without_deal: 0, value: [] }

const delivery = (overrides: Partial<DeliveryMetrics> = {}): DeliveryMetrics => ({
  running: nothing,
  completed: nothing,
  quiet_projects: { count: 0, list: { path: '/projects/', params: { quiet: 'true' } } },
  ...overrides,
})

// The panel links into the app, so it needs a router around it.
async function show(data: DeliveryMetrics) {
  const router = createRouter({
    routeTree: createRootRoute({ component: () => <DeliveryPanel delivery={data} period="This quarter" /> }),
    history: createMemoryHistory(),
  })
  render(<RouterProvider router={router as never} />)
  return screen.findByRole('region', { name: 'Delivery' })
}

describe('DeliveryPanel', () => {
  test('says there are none', async () => {
    const panel = await show(delivery())

    expect(panel).toHaveTextContent('Running' + 'none')
    expect(panel).toHaveTextContent('Completed this quarter' + 'none')
  })

  test('keeps currencies apart, and says what has no amount or no deal', async () => {
    const panel = await show(
      delivery({
        running: {
          projects: 4,
          without_deal: 1,
          value: [
            { currency: 'EUR', count: 1, value: '10000.00', open_ended: 0 },
            { currency: 'USD', count: 2, value: '500.00', open_ended: 1 },
          ],
        },
        completed: { projects: 1, without_deal: 1, value: [] },
      }),
    )

    expect(panel).toHaveTextContent('4 projects · 10,000.00 EUR · 500.00 USD · 1 open-ended · 1 with no deal')
    expect(panel).toHaveTextContent('1 project · 1 with no deal')
  })

  test('links the quiet projects to their list', async () => {
    await show(delivery())

    expect(screen.getByRole('link', { name: 'Running projects with no activity in 30 days' })).toHaveAttribute(
      'href',
      '/projects?quiet=true',
    )
  })
})
