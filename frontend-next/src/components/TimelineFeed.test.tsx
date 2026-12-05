import { render, screen } from '@testing-library/react'
import type { ReactNode } from 'react'
import { describe, expect, test, vi } from 'vitest'
import type { TimelineItemRead } from '../api/types'
import { TimelineFeed } from './TimelineFeed'

vi.mock('@tanstack/react-router', () => ({
  Link: ({ children, className }: { children: ReactNode; className?: string }) => (
    <a href="/" className={className}>
      {children}
    </a>
  ),
}))

const interaction = (metadata: Record<string, unknown>): TimelineItemRead =>
  ({
    id: 'i-1',
    item_type: 'interaction',
    timestamp: '2026-06-10T10:00:00Z',
    title: 'They called',
    description: null,
    metadata,
  }) as TimelineItemRead

describe('TimelineFeed', () => {
  test('shows who started an interaction as an arrow', () => {
    render(<TimelineFeed items={[interaction({ kind: 'call', direction: 'inbound', done: true })]} />)

    expect(screen.getByRole('img', { name: 'Inbound' })).toHaveTextContent('←')
  })

  test('reads an interaction without a direction as outbound', () => {
    render(<TimelineFeed items={[interaction({ kind: 'note', done: true })]} />)

    expect(screen.getByRole('img', { name: 'Outbound' })).toHaveTextContent('→')
  })
})
