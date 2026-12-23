import { render, screen, within } from '@testing-library/react'
import { afterEach, describe, expect, test, vi } from 'vitest'
import { outreach } from '../test/fixtures'
import { OutreachPanel } from './OutreachPanel'

vi.mock('@tanstack/react-router', () => ({
  Link: ({ to, children }: { to: string; children: React.ReactNode }) => <a href={to}>{children}</a>,
}))

afterEach(() => {
  window.history.replaceState(null, '', '/')
})

describe('OutreachPanel', () => {
  test('shows each rate with both of its counts', () => {
    const data = outreach()
    data.rates.letter_to_reply = { rate: 0.25, advanced: 3, out_of: 12 }
    data.rates.offer_to_won = { rate: 0.5, advanced: 1, out_of: 2 }
    render(<OutreachPanel outreach={data} />)

    expect(screen.getByText('25% · 3 of 12')).toBeInTheDocument()
    expect(screen.getByText('50% · 1 of 2')).toBeInTheDocument()
  })

  test('shows a dash, not 0%, for a rate with nothing to divide by', () => {
    render(<OutreachPanel outreach={outreach()} />)

    expect(screen.getAllByText('– · 0 of 0')).toHaveLength(4)
    expect(screen.queryByText(/^0%/)).not.toBeInTheDocument()
  })

  test('puts last week beside the last 90 days', () => {
    const data = outreach()
    data.last_week.letters_sent = 2
    data.last_90_days.letters_sent = 17
    render(<OutreachPanel outreach={data} />)

    const row = screen.getByRole('row', { name: /Letters sent/ })
    expect(within(row).getAllByRole('cell').map((c) => c.textContent)).toEqual(['2', '17'])
  })

  test('shows the sequence figures from the same response', () => {
    const data = outreach({ sequence_steps_due: 4 })
    data.last_week.sequences_replied = 1
    data.last_90_days.sequences_replied = 6
    render(<OutreachPanel outreach={data} />)

    const row = screen.getByRole('row', { name: /Sequences stopped by a reply/ })
    expect(within(row).getAllByRole('cell').map((c) => c.textContent)).toEqual(['1', '6'])
    expect(screen.getByText('Sequence steps due by Sunday').closest('li')).toHaveTextContent('4')
  })

  test('says it ignores the period switch', () => {
    render(<OutreachPanel outreach={outreach()} />)

    expect(screen.getByText(/period switch does not apply/)).toBeInTheDocument()
  })

  test('lists open offers per currency without adding them together', () => {
    const data = outreach({
      open_offers: [
        { currency: 'EUR', count: 3, value: '1500.00', open_ended: 1 },
        { currency: 'USD', count: 1, value: '300.00', open_ended: 0 },
      ],
    })
    render(<OutreachPanel outreach={data} />)

    const row = screen.getByText('Open offers').closest('li')!
    expect(row).toHaveTextContent('3 (')
    expect(row).toHaveTextContent('1 without an amount')
    expect(row).toHaveTextContent('1 (')
    expect(row).toHaveTextContent(/€|EUR/)
    expect(row).toHaveTextContent(/\$|USD/)
  })

  test('names the sources of new conversations, and those with none recorded', () => {
    const data = outreach()
    data.last_week.new_conversations_by_source = [
      { source: 'job_board', count: 2 },
      { source: null, count: 1 },
    ]
    render(<OutreachPanel outreach={data} />)

    expect(screen.getByText('job board').closest('li')).toHaveTextContent('2')
    expect(screen.getByText('not recorded').closest('li')).toHaveTextContent('1')
  })

  test('marks what is not built yet, with the issue it waits on', () => {
    render(<OutreachPanel outreach={outreach()} />)

    expect(screen.getByRole('link', { name: '#550' })).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: '#551' })).not.toBeInTheDocument()
  })

  test('shows who is due for keep-in-touch, linked to the list', () => {
    render(<OutreachPanel outreach={outreach({ keep_in_touch_due: 7 })} />)

    const row = screen.getByText('Keep in touch due').closest('li')!
    expect(within(row).getByRole('link', { name: '7' })).toHaveAttribute('href', '/keep-in-touch')
  })

  test('shows active partnerships against their total and the goal', () => {
    render(<OutreachPanel outreach={outreach({ partnerships: { active: 1, total: 3 } })} />)

    expect(screen.getByText('Active partnerships').closest('li')).toHaveTextContent('1 of 3 · goal 1–2')
  })

  test('scrolls to itself when the page was opened at #outreach', () => {
    const scrollIntoView = vi.fn()
    window.HTMLElement.prototype.scrollIntoView = scrollIntoView
    window.history.replaceState(null, '', '/numbers#outreach')

    render(<OutreachPanel outreach={outreach()} />)

    expect(scrollIntoView).toHaveBeenCalled()
  })
})
