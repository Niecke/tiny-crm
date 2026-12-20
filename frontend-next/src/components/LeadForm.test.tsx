import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, test, vi } from 'vitest'
import { LeadForm } from './LeadForm'

const renderForm = (initial?: Parameters<typeof LeadForm>[0]['initial']) => {
  const onSubmit = vi.fn()
  render(
    <LeadForm initial={initial} onSubmit={onSubmit} submitLabel="Save and approve" pending={false} error={null} cancel={null} />,
  )
  return onSubmit
}

describe('LeadForm', () => {
  test('company name, source and collected are required', async () => {
    const onSubmit = renderForm()
    await userEvent.click(screen.getByRole('button', { name: 'Save and approve' }))
    expect(await screen.findByText('Company name is required.')).toBeInTheDocument()
    expect(screen.getByText('Source is required.')).toBeInTheDocument()
    expect(screen.getByText('Collected is required.')).toBeInTheDocument()
    expect(onSubmit).not.toHaveBeenCalled()
  })

  test('sends the proposed fields, blanks as null, and no status or contact fields', async () => {
    const onSubmit = renderForm({
      company_name: 'Foo GmbH',
      source: 'WKO',
      collected_on: '2026-12-01',
      city: 'Graz',
      score: 7,
      verdict: 'warm',
    })
    await userEvent.click(screen.getByRole('button', { name: 'Save and approve' }))
    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1))
    expect(onSubmit).toHaveBeenCalledWith({
      company_name: 'Foo GmbH',
      source: 'WKO',
      collected_on: '2026-12-01',
      address: null,
      postal_code: null,
      city: 'Graz',
      industry: null,
      firmenbuch_number: null,
      domain: null,
      source_url: null,
      score: 7,
      verdict: 'warm',
      category: null,
      entry_angle: null,
    })
  })

  test('an edited company name is sent, trimmed', async () => {
    const onSubmit = renderForm({ company_name: 'Foo', source: 'WKO', collected_on: '2026-12-01' })
    const name = screen.getByRole('textbox', { name: 'Company name' })
    await userEvent.clear(name)
    await userEvent.type(name, '  Foo Web GmbH ')
    await userEvent.click(screen.getByRole('button', { name: 'Save and approve' }))
    await waitFor(() => expect(onSubmit).toHaveBeenCalled())
    expect(onSubmit.mock.calls[0][0].company_name).toBe('Foo Web GmbH')
  })

  test('a source URL that is not http(s) is refused', async () => {
    const onSubmit = renderForm({
      company_name: 'Foo',
      source: 'WKO',
      collected_on: '2026-12-01',
      source_url: 'javascript:alert(1)',
    })
    await userEvent.click(screen.getByRole('button', { name: 'Save and approve' }))
    expect(await screen.findByText('Start with http:// or https://.')).toBeInTheDocument()
    expect(onSubmit).not.toHaveBeenCalled()
  })
})
