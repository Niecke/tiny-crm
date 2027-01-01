import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, test, vi } from 'vitest'
import type { DealCreate } from '../api/types'
import { contact, deal } from '../test/fixtures'
import { withQueryClient } from '../test/query'
import { http, server, testApi } from '../test/server'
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

describe('DealForm organization from the contact', () => {
  const atAcme = { organization_id: 'org-1', organization_name: 'ACME' }

  function renderWith(initial?: ReturnType<typeof deal>) {
    const items = [
      contact({ id: 'contact-1', name: 'Maria Huber', ...atAcme }),
      contact({ id: 'contact-2', name: 'Ada Berger', ...atAcme }),
      contact({ id: 'contact-3', name: 'Solo Sam' }),
    ]
    server.use(
      http.get('/contacts/', ({ response }) => response(200).json({ items, total: items.length, skip: 0, limit: 50 })),
      http.get('/organizations/', ({ response }) => response(200).json({ items: [], total: 0, skip: 0, limit: 50 })),
    )
    const onSubmit = vi.fn<(body: DealCreate) => void>()
    const { wrapper } = withQueryClient()
    render(
      <DealForm initial={initial} onSubmit={onSubmit} submitLabel="Save" pending={false} error={null} cancel={null} />,
      { wrapper },
    )
    return onSubmit
  }

  const organizationField = () => screen.getByRole('combobox', { name: 'Organization' })

  async function pick(name: string) {
    const field = screen.getByRole('combobox', { name: 'Contact' })
    await userEvent.clear(field)
    await userEvent.type(field, name.slice(0, 3))
    await userEvent.click(await screen.findByRole('option', { name: new RegExp(name) }))
  }

  async function submitted(onSubmit: ReturnType<typeof renderWith>) {
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(onSubmit).toHaveBeenCalled())
    return onSubmit.mock.calls[0][0]
  }

  test('a picked contact fills an empty organization', async () => {
    const onSubmit = renderWith(deal())
    await pick('Maria Huber')
    expect(organizationField()).toHaveValue('ACME')
    expect(await submitted(onSubmit)).toMatchObject({ contact_id: 'contact-1', organization_id: 'org-1' })
  }, 20000)

  test('a chosen organization is kept', async () => {
    const onSubmit = renderWith(deal({ organization_id: 'org-9', organization_name: 'Globex' }))
    await pick('Maria Huber')
    expect(organizationField()).toHaveValue('Globex')
    expect(await submitted(onSubmit)).toMatchObject({ organization_id: 'org-9' })
  }, 20000)

  test('a contact without an organization changes nothing', async () => {
    const onSubmit = renderWith(deal())
    await pick('Solo Sam')
    expect(organizationField()).toHaveValue('')
    expect(await submitted(onSubmit)).toMatchObject({ contact_id: 'contact-3', organization_id: null })
  }, 20000)

  test('a cleared organization is filled again by the next pick', async () => {
    const onSubmit = renderWith(deal())
    await pick('Maria Huber')
    await userEvent.clear(organizationField())
    await userEvent.keyboard('{Escape}')
    expect(organizationField()).toHaveValue('')
    await pick('Ada Berger')
    expect(organizationField()).toHaveValue('ACME')
    expect(await submitted(onSubmit)).toMatchObject({ contact_id: 'contact-2', organization_id: 'org-1' })
  }, 20000)
})
