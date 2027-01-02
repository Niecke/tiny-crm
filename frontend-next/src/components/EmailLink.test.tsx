import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, test } from 'vitest'
import { EmailLink } from './EmailLink'

describe('EmailLink', () => {
  test('is a mailto: link when the basis allows email', () => {
    render(
      <EmailLink email="ada@example.com" channel={{ first_contact_basis: 'consent_given', do_not_contact: false }} />,
    )
    expect(screen.getByRole('link', { name: 'ada@example.com' }).getAttribute('href')).toBe('mailto:ada@example.com')
  })

  test('without a basis shows the address and the reason, but no link', () => {
    render(
      <EmailLink
        email="office@acme.example"
        channel={{ first_contact_basis: 'postal_or_in_person_only', do_not_contact: false }}
      />,
    )
    expect(screen.queryByRole('link')).toBeNull()
    expect(screen.getByText('office@acme.example')).toBeTruthy()
    expect(screen.getByText('No basis for unsolicited email — postal or in person only')).toBeTruthy()
  })

  test('do not contact wins over consent', () => {
    render(
      <EmailLink email="ada@example.com" channel={{ first_contact_basis: 'consent_given', do_not_contact: true }} />,
    )
    expect(screen.queryByRole('link')).toBeNull()
    expect(screen.getByText('Do not contact')).toBeTruthy()
  })

  const blocked = { first_contact_basis: 'postal_or_in_person_only', do_not_contact: false }
  const basisLink = <a href="/edit">Set the contact basis</a>

  test('pressing a blocked address explains it and offers the given link', async () => {
    render(<EmailLink email="ada@example.com" channel={blocked} basisLink={basisLink} />)
    await userEvent.click(screen.getByRole('button', { name: 'ada@example.com' }))
    expect(screen.getByRole('dialog')).toHaveTextContent('No contact basis is recorded')
    expect(screen.getByRole('link', { name: 'Set the contact basis' })).toBeTruthy()
  })

  test('opens with the keyboard, and has no link unless one is given', async () => {
    render(<EmailLink email="ada@example.com" channel={blocked} />)
    await userEvent.tab()
    await userEvent.keyboard('{Enter}')
    expect(screen.getByRole('dialog')).toHaveTextContent('No contact basis is recorded')
    expect(screen.queryByRole('link')).toBeNull()
  })

  test('"do not contact" overrides every basis and offers no link', async () => {
    render(
      <EmailLink email="ada@example.com" channel={{ ...blocked, do_not_contact: true }} basisLink={basisLink} />,
    )
    await userEvent.click(screen.getByRole('button', { name: 'ada@example.com' }))
    expect(screen.getByRole('dialog')).toHaveTextContent('This overrides every basis.')
    expect(screen.queryByRole('link')).toBeNull()
  })
})
