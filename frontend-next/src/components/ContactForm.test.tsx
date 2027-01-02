import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, test, vi } from 'vitest'
import { contact } from '../test/fixtures'
import { withQueryClient } from '../test/query'
import { http, server, testApi } from '../test/server'
import { ContactForm } from './ContactForm'

vi.mock('@tanstack/react-router', () => ({
  useRouteContext: () => ({ api: testApi() }),
  Link: ({ children }: { children: React.ReactNode }) => <a href="/">{children}</a>,
}))

function renderForm(initial?: ReturnType<typeof contact>) {
  const bodies: unknown[] = []
  const { wrapper } = withQueryClient()
  render(
    <ContactForm
      initial={initial}
      onSubmit={(b) => bodies.push(b)}
      submitLabel="Save"
      pending={false}
      error={null}
      cancel={null}
    />,
    { wrapper },
  )
  return bodies
}

const intervalButton = () => screen.getByRole('button', { name: /Keep in touch/ })
const pick = async (field: RegExp, option: string) => {
  await userEvent.click(screen.getByRole('button', { name: field }))
  await userEvent.click(await screen.findByRole('option', { name: option }))
}

describe('ContactForm keep in touch', () => {
  test('is off for a new contact', () => {
    renderForm()
    expect(intervalButton()).toHaveTextContent('Off')
  })

  test('choosing the type Customer or Partner fills in 90 days', async () => {
    renderForm()
    await pick(/Type/, 'Partner')
    expect(intervalButton()).toHaveTextContent('90 days')
  })

  test('choosing the status Customer fills in 90 days', async () => {
    renderForm()
    await pick(/Status/, 'Customer')
    expect(intervalButton()).toHaveTextContent('90 days')
  })

  test('a partner switched off stays off when the status becomes Customer', async () => {
    renderForm(contact({ relation_type: 'partner', keep_in_touch_days: null }))
    await pick(/Status/, 'Customer')
    expect(intervalButton()).toHaveTextContent('Off')
  })

  test('another type leaves it off', async () => {
    renderForm()
    await pick(/Type/, 'Network')
    expect(intervalButton()).toHaveTextContent('Off')
  })

  test('an interval chosen by hand is not overwritten, not even by Off', async () => {
    renderForm()
    await pick(/Keep in touch/, '30 days')
    await pick(/Type/, 'Customer')
    expect(intervalButton()).toHaveTextContent('30 days')
  })

  test('an interval that is not a preset is shown and saved as it is', async () => {
    const bodies = renderForm(contact({ keep_in_touch_days: 45 }))
    expect(intervalButton()).toHaveTextContent('45 days')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(bodies).toMatchObject([{ keep_in_touch_days: 45 }])
  })

  test('off is sent as null', async () => {
    const bodies = renderForm(contact())
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(bodies).toMatchObject([{ keep_in_touch_days: null }])
  })
})

describe('ContactForm keep', () => {
  test('sends the checkbox', async () => {
    const bodies = renderForm(contact())
    await userEvent.click(screen.getByRole('checkbox', { name: /Keep/ }))
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(bodies).toMatchObject([{ retention_keep: true }]))
  })
})

const basis = () => screen.queryByRole('button', { name: /Basis/ })
const more = () => screen.getByRole('button', { name: 'More fields' })
const save = () => userEvent.click(screen.getByRole('button', { name: 'Save' }))
const type = (field: string, text: string) => userEvent.type(screen.getByRole('textbox', { name: field }), text)

describe('ContactForm first contact', () => {
  beforeEach(() => {
    // Typing a name or an address looks for duplicates.
    server.use(
      http.get('/contacts/duplicates', ({ response }) => response(200).json([])),
    )
  })

  test('asks for the basis only once there is an email, between it and the phone', async () => {
    renderForm()
    expect(basis()).not.toBeInTheDocument()
    await type('Email', 'ada@example.com')
    const select = basis()!
    const follows = Node.DOCUMENT_POSITION_FOLLOWING
    expect(screen.getByRole('textbox', { name: 'Email' }).compareDocumentPosition(select) & follows).toBeTruthy()
    expect(select.compareDocumentPosition(screen.getByRole('textbox', { name: 'Phone' })) & follows).toBeTruthy()
  })

  test('saves an untouched basis as none recorded', async () => {
    const bodies = renderForm()
    await type('Name', 'Ada')
    await type('Email', 'ada@example.com')
    await save()
    await waitFor(() => expect(bodies).toMatchObject([{ first_contact_basis: 'postal_or_in_person_only' }]))
  })

  test('saves the chosen basis, with consent fields for "Consent given"', async () => {
    const bodies = renderForm()
    await type('Name', 'Ada')
    await type('Email', 'ada@example.com')
    expect(screen.queryByRole('textbox', { name: 'Consent source' })).not.toBeInTheDocument()
    await pick(/Basis/, 'Consent given')
    expect(screen.getByRole('group', { name: 'Consent since' })).toBeInTheDocument()
    await type('Consent source', 'Trade fair')
    await save()
    await waitFor(() =>
      expect(bodies).toMatchObject([{ first_contact_basis: 'consent_given', consent_source: 'Trade fair' }]),
    )
  })

  test('shows a recorded consent and keeps it', async () => {
    const bodies = renderForm(contact({ consent_source: 'Trade fair' }))
    expect(screen.getByRole('textbox', { name: 'Consent source' })).toHaveValue('Trade fair')
    await save()
    await waitFor(() => expect(bodies).toMatchObject([{ consent_source: 'Trade fair' }]))
  })

  test('shows a recorded basis even without an email', () => {
    renderForm(contact({ email: null, first_contact_basis: 'existing_relationship' }))
    expect(basis()).toBeInTheDocument()
  })

  test('asks nothing of a proposed contact without an email or a basis', () => {
    // A proposal's payload holds only what the agent set, plus the empty lists.
    renderForm({ name: 'Ada', tags: [] as string[] } as ReturnType<typeof contact>)
    expect(basis()).not.toBeInTheDocument()
  })

  test('keeps the consent row while its source is emptied to be retyped', async () => {
    renderForm()
    await type('Email', 'ada@example.com')
    await pick(/Basis/, 'Consent given')
    await type('Consent source', 'Fair')
    await pick(/Basis/, 'Existing relationship')
    const source = screen.getByRole('textbox', { name: 'Consent source' })
    await userEvent.clear(source)
    expect(source).toBeInTheDocument()
    expect(source).toHaveFocus()
  })

  test('offers "Do not contact" without an email', async () => {
    const bodies = renderForm()
    await type('Name', 'Ada')
    await userEvent.click(screen.getByRole('checkbox', { name: /Do not contact/ }))
    await save()
    await waitFor(() => expect(bodies).toMatchObject([{ do_not_contact: true }]))
  })
})

describe('ContactForm more fields', () => {
  test('is closed for a new contact and open on an edit', () => {
    renderForm()
    expect(more()).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByRole('textbox', { name: 'Website' })).not.toBeInTheDocument()
    cleanup()
    renderForm(contact())
    expect(more()).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByRole('textbox', { name: 'Website' })).toBeInTheDocument()
  })

  test('sends a value typed there after it is closed again', async () => {
    const bodies = renderForm()
    await type('Name', 'Ada')
    await userEvent.click(more())
    await type('Website', 'example.com')
    await userEvent.click(more())
    await save()
    await waitFor(() => expect(bodies).toMatchObject([{ website: 'example.com' }]))
  })

  test('opens on an invalid field inside and focuses it', async () => {
    const bodies = renderForm()
    await type('Name', 'Ada')
    await userEvent.click(more())
    await type('Country', '1')
    await userEvent.click(more())
    await save()
    await waitFor(() => expect(screen.getByRole('textbox', { name: 'Country' })).toHaveFocus())
    expect(more()).toHaveAttribute('aria-expanded', 'true')
    expect(bodies).toEqual([])
  })
})
