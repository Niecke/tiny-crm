import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { HttpResponse } from 'msw'
import { describe, expect, test, vi } from 'vitest'
import type { InteractionCreate, InteractionRead } from '../api/types'
import { withQueryClient } from '../test/query'
import { enrollment, sequenceTemplate } from '../test/fixtures'
import { http, server, testApi } from '../test/server'
import { InteractionForm } from './InteractionForm'

// The link pickers read the API client from the authed route; a test has no router.
vi.mock('@tanstack/react-router', () => ({ useRouteContext: () => ({ api: testApi() }) }))

function renderForm(
  initial?: InteractionRead & { follow_up_days?: number; sequence_template_id?: string },
  creating?: boolean,
  preset: { deal_id?: string } = {},
) {
  const onSubmit = vi.fn<(body: InteractionCreate) => void>()
  const { wrapper } = withQueryClient()
  render(
    <InteractionForm
      initial={initial}
      creating={creating}
      preset={preset}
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
    expect(screen.queryByRole('radio', { name: 'Follow-up task' })).not.toBeInTheDocument()

    await pickKind(user, 'Letter')
    expect(screen.getByRole('radio', { name: 'Follow-up task' })).toBeChecked()
    expect(screen.getByRole('textbox', { name: 'Follow up in (days)' })).toHaveValue('10')

    await fillSubjectAndSave(user)
    await waitFor(() => expect(onSubmit).toHaveBeenCalledOnce())
    expect(onSubmit.mock.calls[0][0]).toMatchObject({ kind: 'letter', follow_up_days: 10 })
  })

  test('is not sent once Nothing is chosen', async () => {
    const { onSubmit, user } = renderForm()
    await pickKind(user, 'Mail')
    await user.click(screen.getByRole('radio', { name: 'Nothing' }))
    expect(screen.queryByRole('textbox', { name: 'Follow up in (days)' })).not.toBeInTheDocument()

    await fillSubjectAndSave(user)
    await waitFor(() => expect(onSubmit).toHaveBeenCalledOnce())
    expect(onSubmit.mock.calls[0][0]).not.toHaveProperty('follow_up_days')
  })

  test('is not offered for other kinds', async () => {
    const { onSubmit, user } = renderForm()
    await pickKind(user, 'Call')
    expect(screen.queryByRole('radio', { name: 'Follow-up task' })).not.toBeInTheDocument()

    await fillSubjectAndSave(user)
    await waitFor(() => expect(onSubmit).toHaveBeenCalledOnce())
    expect(onSubmit.mock.calls[0][0]).not.toHaveProperty('follow_up_days')
  })

  test('is not offered when editing a letter', () => {
    renderForm(storedLetter)
    expect(screen.queryByRole('radio', { name: 'Follow-up task' })).not.toBeInTheDocument()
  })

  // "Save and approve" on an agent's create proposal: prefilled, but still new.
  test('keeps a proposed follow-up when a create proposal is edited', async () => {
    const { onSubmit, user } = renderForm({ ...storedLetter, follow_up_days: 7 }, true)
    expect(screen.getByRole('radio', { name: 'Follow-up task' })).toBeChecked()
    expect(screen.getByRole('textbox', { name: 'Follow up in (days)' })).toHaveValue('7')

    await user.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(onSubmit).toHaveBeenCalledOnce())
    expect(onSubmit.mock.calls[0][0]).toMatchObject({ kind: 'letter', follow_up_days: 7 })
  })

  test('offers but does not add a follow-up the proposal did not ask for', async () => {
    const { onSubmit, user } = renderForm(storedLetter, true)
    expect(screen.getByRole('radio', { name: 'Nothing' })).toBeChecked()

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
    expect(screen.getByRole('radio', { name: 'Nothing' })).toBeChecked()

    await fillSubjectAndSave(userEvent.setup())
    await waitFor(() => expect(onSubmit).toHaveBeenCalledOnce())
    expect(onSubmit.mock.calls[0][0]).not.toHaveProperty('follow_up_days')
  })
})

// #548: a new letter or email can start an outreach sequence on its deal.
describe('InteractionForm sequence', () => {
  const page = <T,>(items: T[]) => ({ items, total: items.length, skip: 0, limit: 200 })
  const handlers = (running = false) =>
    server.use(
      http.get('/sequences/templates', () => HttpResponse.json(page([sequenceTemplate()]))),
      http.get('/sequences/enrollments', () => HttpResponse.json(page(running ? [enrollment()] : []))),
      http.get('/deals/{deal_id}', () => HttpResponse.json({ id: 'deal-1', title: 'Platform migration' } as never)),
      http.get('/deals/', () => HttpResponse.json(page([]))),
    )

  test('is sent as sequence_template_id, instead of a follow-up', async () => {
    handlers()
    const { onSubmit, user } = renderForm(undefined, undefined, { deal_id: 'deal-1' })
    await pickKind(user, 'Letter')

    await user.click(screen.getByRole('radio', { name: 'Start sequence' }))
    expect(screen.queryByRole('textbox', { name: 'Follow up in (days)' })).not.toBeInTheDocument()
    expect(await screen.findByRole('button', { name: /Sequence/ })).toHaveTextContent('Letter + LinkedIn')

    await fillSubjectAndSave(user)
    await waitFor(() => expect(onSubmit).toHaveBeenCalledOnce())
    const body = onSubmit.mock.calls[0][0]
    expect(body).toMatchObject({ kind: 'letter', sequence_template_id: 'template-1' })
    expect(body).not.toHaveProperty('follow_up_days')
  })

  test('needs a linked deal', async () => {
    handlers()
    const { onSubmit, user } = renderForm()
    await pickKind(user, 'Letter')
    await user.click(screen.getByRole('radio', { name: 'Start sequence' }))
    await fillSubjectAndSave(user)

    expect(await screen.findByText('Link a deal to start a sequence on it.')).toBeInTheDocument()
    expect(onSubmit).not.toHaveBeenCalled()
  })

  test('says so, and preselects Nothing, when the deal is already in a sequence', async () => {
    handlers(true)
    const { onSubmit, user } = renderForm(undefined, undefined, { deal_id: 'deal-1' })
    await pickKind(user, 'Letter')

    expect(await screen.findByText(/already in the sequence “Letter \+ LinkedIn”/)).toBeInTheDocument()
    await waitFor(() => expect(screen.getByRole('radio', { name: 'Nothing' })).toBeChecked())

    await fillSubjectAndSave(user)
    await waitFor(() => expect(onSubmit).toHaveBeenCalledOnce())
    const body = onSubmit.mock.calls[0][0]
    expect(body).not.toHaveProperty('follow_up_days')
    expect(body).not.toHaveProperty('sequence_template_id')
  })

  test('is not offered for an inbound letter', async () => {
    handlers()
    const { user } = renderForm(undefined, undefined, { deal_id: 'deal-1' })
    await pickKind(user, 'Letter')
    await user.click(screen.getByRole('button', { name: /Direction/ }))
    await user.click(await screen.findByRole('option', { name: 'Inbound' }))

    expect(screen.queryByRole('radio', { name: 'Start sequence' })).not.toBeInTheDocument()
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
