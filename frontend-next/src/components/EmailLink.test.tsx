import { render, screen } from '@testing-library/react'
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
})
