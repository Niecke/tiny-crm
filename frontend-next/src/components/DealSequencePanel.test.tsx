import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { HttpResponse } from 'msw'
import { describe, expect, test, vi } from 'vitest'
import { deal, enrollment, sequenceTemplate } from '../test/fixtures'
import { withQueryClient } from '../test/query'
import { http, server, testApi } from '../test/server'
import { DealSequencePanel } from './DealSequencePanel'

vi.mock('@tanstack/react-router', () => ({
  Link: ({ children }: { children: React.ReactNode }) => <a href="/">{children}</a>,
}))

const page = <T,>(items: T[]) => ({ items, total: items.length, skip: 0, limit: 20 })

function renderPanel(items: ReturnType<typeof enrollment>[], dealOverrides = {}) {
  server.use(
    http.get('/sequences/enrollments', () => HttpResponse.json(page(items))),
    http.get('/sequences/templates', () => HttpResponse.json(page([sequenceTemplate()]))),
  )
  const { wrapper } = withQueryClient()
  render(<DealSequencePanel api={testApi()} deal={deal(dealOverrides)} now={Date.parse('2026-12-21T12:00:00Z')} />, {
    wrapper,
  })
  return userEvent.setup()
}

describe('DealSequencePanel', () => {
  test('shows where a running sequence stands', async () => {
    renderPanel([enrollment()])

    expect(await screen.findByText('Letter + LinkedIn')).toBeInTheDocument()
    expect(screen.getByRole('list', { name: 'Steps' })).toHaveTextContent('Send letter to Maria Huber')
    expect(screen.getByRole('button', { name: 'Skip step' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Start sequence' })).not.toBeInTheDocument()
  })

  test('marks a due date in the past as late', async () => {
    renderPanel([enrollment({ next_due: '2026-12-10T22:59:00Z' })])
    await screen.findByText('Letter + LinkedIn')

    expect(document.querySelector('.late')).not.toBeNull()
  })

  test('says so when the step task was archived by hand', async () => {
    renderPanel([enrollment({ current_task_archived: true })])

    expect(await screen.findByText(/archived by hand/)).toBeInTheDocument()
  })

  test('skips the step after a confirmation', async () => {
    let skipped = 0
    server.use(
      http.post('/sequences/enrollments/{enrollment_id}/skip', () => {
        skipped += 1
        return HttpResponse.json(enrollment())
      }),
    )
    const user = renderPanel([enrollment()])

    await user.click(await screen.findByRole('button', { name: 'Skip step' }))
    expect(skipped).toBe(0)
    const dialog = await screen.findByRole('alertdialog').catch(() => screen.findByRole('dialog'))
    await user.click(within(dialog).getByRole('button', { name: 'Skip step' }))
    await waitFor(() => expect(skipped).toBe(1))
  })

  test('offers to start one on a lead, and starts the chosen one', async () => {
    const bodies: unknown[] = []
    server.use(
      http.post('/sequences/enrollments', async ({ request }) => {
        bodies.push(await request.json())
        return HttpResponse.json(enrollment(), { status: 201 })
      }),
    )
    const user = renderPanel([], { stage: 'lead' })

    await user.click(await screen.findByRole('button', { name: 'Start sequence' }))
    await waitFor(() => expect(bodies).toEqual([{ sequence_template_id: 'template-1', deal_id: 'deal-1' }]))
  })

  test('shows how the last sequence ended', async () => {
    renderPanel([enrollment({ status: 'replied', end_reason: null, ended_at: '2026-12-05T10:00:00Z' })])

    expect(await screen.findByText(/Last sequence: Letter \+ LinkedIn/)).toHaveTextContent('replied')
  })

  test('says nothing about a won deal that never had one', async () => {
    renderPanel([], { stage: 'won' })
    await waitFor(() => expect(screen.queryByRole('region', { name: 'Sequence' })).not.toBeInTheDocument())
  })
})
