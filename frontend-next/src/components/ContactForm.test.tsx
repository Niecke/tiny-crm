import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, test, vi } from 'vitest'
import { contact } from '../test/fixtures'
import { withQueryClient } from '../test/query'
import { testApi } from '../test/server'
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
