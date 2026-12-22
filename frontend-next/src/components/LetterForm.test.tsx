import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, test, vi } from 'vitest'
import { letter } from '../test/fixtures'
import { LetterForm } from './LetterForm'

const renderForm = (over: Parameters<typeof letter>[0] = {}, props: Partial<Parameters<typeof LetterForm>[0]> = {}) => {
  const onSubmit = vi.fn()
  const onDirtyChange = vi.fn()
  render(
    <LetterForm
      letter={letter(over)}
      onSubmit={onSubmit}
      onDirtyChange={onDirtyChange}
      pending={false}
      error={null}
      {...props}
    />,
  )
  return { onSubmit, onDirtyChange }
}

describe('LetterForm', () => {
  test('a draft has an input for every frontmatter key and the text', () => {
    renderForm()
    for (const name of ['Company', 'Contact line', 'Street', 'Postcode and city', 'Subject', 'QR code link', 'Written by', 'Text']) {
      expect(screen.getByRole('textbox', { name })).toBeInTheDocument()
    }
    expect(screen.getByRole('textbox', { name: 'Subject' })).toHaveValue('Zweiter Blick')
    expect(screen.getByRole('checkbox', { name: /QR code/ })).toBeChecked()
    expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled()
  })

  test('saving sends every field, with a cleared one as null', async () => {
    const { onSubmit } = renderForm()
    const subject = screen.getByRole('textbox', { name: 'Subject' })
    await userEvent.clear(subject)
    await userEvent.type(subject, 'Neuer Betreff')
    await userEvent.clear(screen.getByRole('textbox', { name: 'Contact line' }))
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(onSubmit).toHaveBeenCalled())
    expect(onSubmit.mock.calls[0][0]).toMatchObject({
      recipient_company: 'Foo GmbH',
      recipient_contact: null,
      subject: 'Neuer Betreff',
      letter_date: null,
      language: null,
      qr_code: true,
      qr_url: null,
    })
  })

  test('a link that is not http(s) is refused on the field', async () => {
    const { onSubmit } = renderForm()
    await userEvent.type(screen.getByRole('textbox', { name: 'QR code link' }), 'ftp://x')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(await screen.findByText(/starting with http/)).toBeInTheDocument()
    expect(onSubmit).not.toHaveBeenCalled()
  })

  test('the page is told when there are unsaved changes', async () => {
    const { onDirtyChange } = renderForm()
    await userEvent.type(screen.getByRole('textbox', { name: 'Subject' }), '!')
    await waitFor(() => expect(onDirtyChange).toHaveBeenLastCalledWith(true))
  })

  test('the text has a preview', async () => {
    renderForm({ body: 'Ein **fetter** Text' })
    await userEvent.click(screen.getByRole('radio', { name: 'Preview' }))
    expect(screen.getByText('fetter').tagName).toBe('STRONG')
  })

  test('a refusal stays visible above the buttons', () => {
    renderForm({}, { error: new Error('The deal is already decided') })
    expect(screen.getByRole('alert')).toHaveTextContent('The deal is already decided')
  })

  test('a sent letter is text: no inputs, no Save', () => {
    renderForm({ sent_on: '2026-12-21', body: 'Gesendeter Text' })
    expect(screen.queryByRole('textbox')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Save' })).toBeNull()
    expect(screen.getByText('Gesendeter Text')).toBeInTheDocument()
    expect(screen.getByText('Zweiter Blick')).toBeInTheDocument()
    expect(screen.getByText(/Sent on/)).toBeInTheDocument()
  })
})
