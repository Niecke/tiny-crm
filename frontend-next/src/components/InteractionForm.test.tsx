import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, test, vi } from 'vitest'
import type { InteractionCreate, InteractionRead } from '../api/types'
import { withQueryClient } from '../test/query'
import { testApi } from '../test/server'
import { InteractionForm } from './InteractionForm'

// The link pickers read the API client from the authed route; a test has no router.
vi.mock('@tanstack/react-router', () => ({ useRouteContext: () => ({ api: testApi() }) }))

function renderForm(initial?: InteractionRead & { follow_up_days?: number }, creating?: boolean) {
  const onSubmit = vi.fn<(body: InteractionCreate) => void>()
  const { wrapper } = withQueryClient()
  render(
    <InteractionForm
      initial={initial}
      creating={creating}
      onSubmit={onSubmit}
      submitLabel="Save"
      pending={false}
      error={null}
      cancel={null}
    />,
    { wrapper },
  )
  return { onSubmit, user: userEvent.setup() }
}

async function pickKind(user: ReturnType<typeof userEvent.setup>, label: string) {
  await user.click(screen.getByRole('button', { name: /Kind/ }))
  await user.click(await screen.findByRole('option', { name: label }))
}

async function fillSubjectAndSave(user: ReturnType<typeof userEvent.setup>) {
  await user.type(screen.getByRole('textbox', { name: 'Subject' }), 'Intro letter')
  await user.click(screen.getByRole('button', { name: 'Save' }))
}

// #254: a new letter or email can file its own follow-up task.
describe('InteractionForm follow-up', () => {
  test('is offered for a new letter and sent as follow_up_days, 10 by default', async () => {
    const { onSubmit, user } = renderForm()
    expect(screen.queryByRole('checkbox', { name: /Schedule follow-up/ })).not.toBeInTheDocument()

    await pickKind(user, 'Letter')
    expect(screen.getByRole('checkbox', { name: /Schedule follow-up/ })).toBeChecked()
    expect(screen.getByRole('textbox', { name: 'Follow up in (days)' })).toHaveValue('10')

    await fillSubjectAndSave(user)
    await waitFor(() => expect(onSubmit).toHaveBeenCalledOnce())
    expect(onSubmit.mock.calls[0][0]).toMatchObject({ kind: 'letter', follow_up_days: 10 })
  })

  test('is not sent once unticked', async () => {
    const { onSubmit, user } = renderForm()
    await pickKind(user, 'Mail')
    await user.click(screen.getByRole('checkbox', { name: /Schedule follow-up/ }))
    expect(screen.queryByRole('textbox', { name: 'Follow up in (days)' })).not.toBeInTheDocument()

    await fillSubjectAndSave(user)
    await waitFor(() => expect(onSubmit).toHaveBeenCalledOnce())
    expect(onSubmit.mock.calls[0][0]).not.toHaveProperty('follow_up_days')
  })

  test('is not offered for other kinds', async () => {
    const { onSubmit, user } = renderForm()
    await pickKind(user, 'Call')
    expect(screen.queryByRole('checkbox', { name: /Schedule follow-up/ })).not.toBeInTheDocument()

    await fillSubjectAndSave(user)
    await waitFor(() => expect(onSubmit).toHaveBeenCalledOnce())
    expect(onSubmit.mock.calls[0][0]).not.toHaveProperty('follow_up_days')
  })

  test('is not offered when editing a letter', () => {
    renderForm(storedLetter)
    expect(screen.queryByRole('checkbox', { name: /Schedule follow-up/ })).not.toBeInTheDocument()
  })

  // "Save and approve" on an agent's create proposal: prefilled, but still new.
  test('keeps a proposed follow-up when a create proposal is edited', async () => {
    const { onSubmit, user } = renderForm({ ...storedLetter, follow_up_days: 7 }, true)
    expect(screen.getByRole('checkbox', { name: /Schedule follow-up/ })).toBeChecked()
    expect(screen.getByRole('textbox', { name: 'Follow up in (days)' })).toHaveValue('7')

    await user.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(onSubmit).toHaveBeenCalledOnce())
    expect(onSubmit.mock.calls[0][0]).toMatchObject({ kind: 'letter', follow_up_days: 7 })
  })

  test('offers but does not add a follow-up the proposal did not ask for', async () => {
    const { onSubmit, user } = renderForm(storedLetter, true)
    expect(screen.getByRole('checkbox', { name: /Schedule follow-up/ })).not.toBeChecked()

    await user.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(onSubmit).toHaveBeenCalledOnce())
    expect(onSubmit.mock.calls[0][0]).not.toHaveProperty('follow_up_days')
  })
})

// #131: "Log this email" opens the form on a sent mail to that contact.
describe('InteractionForm preset for logging an email', () => {
  test('sends a done, outbound email linked to the contact', async () => {
    const onSubmit = vi.fn<(body: InteractionCreate) => void>()
    const { wrapper } = withQueryClient()
    render(
      <InteractionForm
        preset={{ kind: 'email', contact_id: 'contact-1' }}
        onSubmit={onSubmit}
        submitLabel="Save"
        pending={false}
        error={null}
        cancel={null}
      />,
      { wrapper },
    )
    await fillSubjectAndSave(userEvent.setup())
    await waitFor(() => expect(onSubmit).toHaveBeenCalledOnce())
    expect(onSubmit.mock.calls[0][0]).toMatchObject({
      kind: 'email',
      direction: 'outbound',
      done: true,
      contact_ids: ['contact-1'],
    })
  })

  test('starts without a follow-up when the preset says so', async () => {
    const onSubmit = vi.fn<(body: InteractionCreate) => void>()
    const { wrapper } = withQueryClient()
    render(
      <InteractionForm
        preset={{ kind: 'email', contact_id: 'contact-1', follow_up: false }}
        onSubmit={onSubmit}
        submitLabel="Save"
        pending={false}
        error={null}
        cancel={null}
      />,
      { wrapper },
    )
    expect(screen.getByRole('checkbox', { name: /Schedule follow-up/ })).not.toBeChecked()

    await fillSubjectAndSave(userEvent.setup())
    await waitFor(() => expect(onSubmit).toHaveBeenCalledOnce())
    expect(onSubmit.mock.calls[0][0]).not.toHaveProperty('follow_up_days')
  })
})

const storedLetter: InteractionRead = {
  id: 'interaction-1',
  kind: 'letter',
  direction: 'outbound',
  subject: 'Intro letter',
  notes: null,
  occurred_at: '2026-11-10T10:00:00Z',
  duration_minutes: null,
  done: true,
  tags: [],
  contact_ids: [],
  organization_ids: [],
  deal_ids: [],
  project_ids: [],
  created_at: '2026-11-10T10:00:00Z',
  updated_at: '2026-11-10T10:00:00Z',
  archived_at: null,
  version: 1,
}
