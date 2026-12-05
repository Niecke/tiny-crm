import { render, screen } from '@testing-library/react'
import { describe, expect, test, vi } from 'vitest'
import { deal } from '../test/fixtures'
import { withQueryClient } from '../test/query'
import { testApi } from '../test/server'
import { DealForm } from './DealForm'

vi.mock('@tanstack/react-router', () => ({ useRouteContext: () => ({ api: testApi() }) }))

const renderForm = (initial: ReturnType<typeof deal>) => {
  const { wrapper } = withQueryClient()
  render(<DealForm initial={initial} onSubmit={() => {}} submitLabel="Save" pending={false} error={null} cancel={null} />, {
    wrapper,
  })
  return screen.getByRole('textbox', { name: 'Probability (%)' })
}

describe('DealForm probability', () => {
  test('a decided deal does not prefill its pinned 100/0, so reopening it falls back to the default', () => {
    expect(renderForm(deal({ stage: 'won', probability: 100 }))).toHaveValue('')
  })

  test('a typed probability on a deal in play is prefilled', () => {
    expect(renderForm(deal({ stage: 'proposal', probability: 40 }))).toHaveValue('40')
    expect(screen.getByText('Leave empty to use the stage default.')).toBeInTheDocument()
  })

  test('a draft has no stage default, so the form does not promise one', () => {
    renderForm(deal({ stage: 'draft' }))
    expect(screen.queryByText('Leave empty to use the stage default.')).toBeNull()
  })
})

describe('DealForm source', () => {
  const renderNew = () => {
    const { wrapper } = withQueryClient()
    render(<DealForm onSubmit={() => {}} submitLabel="Create" pending={false} error={null} cancel={null} />, { wrapper })
  }

  test('a new deal says an empty source comes from the contact', () => {
    renderNew()
    expect(screen.getAllByText('From contact').length).toBeGreaterThan(0)
  })

  test('an existing deal with no source says so plainly', () => {
    renderForm(deal({ source: null }))
    expect(screen.queryByText('From contact')).not.toBeInTheDocument()
  })
})
