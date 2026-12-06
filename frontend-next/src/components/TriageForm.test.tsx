import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, test, vi } from 'vitest'
import type { CaptureRead } from '../api/types'
import { contact } from '../test/fixtures'
import { withQueryClient } from '../test/query'
import { http, server, testApi } from '../test/server'
import { TriageForm } from './TriageForm'

vi.mock('@tanstack/react-router', () => ({ useRouteContext: () => ({ api: testApi() }) }))

const capture = (overrides: Partial<CaptureRead> = {}): CaptureRead => ({
  id: 'capture-1',
  raw: 'Ada Lovelace',
  name: 'Ada Lovelace',
  url: null,
  note: null,
  source: null,
  status: 'new',
  triaged_at: null,
  contact_id: null,
  deal_id: null,
  contact_name: null,
  deal_title: null,
  created_at: '2026-12-01T08:00:00Z',
  updated_at: '2026-12-01T08:00:00Z',
  archived_at: null,
  version: 1,
  ...overrides,
})

const ada = contact({ id: 'contact-ada', name: 'Ada Lovelace', email: 'ada@example.com', organization_name: 'Analytical' })

function renderForm() {
  const { wrapper } = withQueryClient()
  render(<TriageForm capture={capture()} hasNext={false} advance={async () => {}} />, { wrapper })
}

describe('TriageForm', () => {
  test('warns about a matching contact, and "Use this contact" files the capture under it', async () => {
    let asked: URLSearchParams | undefined
    server.use(
      http.get('/contacts/duplicates', ({ request, response }) => {
        asked = new URL(request.url).searchParams
        return response(200).json([ada])
      }),
      http.get('/contacts/', ({ response }) => response(200).json({ items: [], total: 0, skip: 0, limit: 50 })),
      http.get('/organizations/', ({ response }) => response(200).json({ items: [], total: 0, skip: 0, limit: 50 })),
    )
    const user = userEvent.setup()
    renderForm()

    const warning = await screen.findByRole('status')
    expect(warning).toHaveTextContent('Possibly already a contact:')
    expect(warning).toHaveTextContent('Ada Lovelace · Analytical · ada@example.com')
    expect(asked?.get('name')).toBe('Ada Lovelace')

    await user.click(within(warning).getByRole('button', { name: 'Use this contact' }))

    expect(screen.getByRole('radio', { name: 'Already a contact' })).toBeChecked()
    expect(screen.getByRole('combobox', { name: 'Contact' })).toHaveValue('Ada Lovelace')
    expect(screen.queryByRole('textbox', { name: 'Name' })).toBeNull()
  })

  test('says nothing when nobody matches', async () => {
    let asked = false
    server.use(
      http.get('/contacts/duplicates', ({ response }) => {
        asked = true
        return response(200).json([])
      }),
      http.get('/organizations/', ({ response }) => response(200).json({ items: [], total: 0, skip: 0, limit: 50 })),
    )
    renderForm()

    await vi.waitFor(() => expect(asked).toBe(true))
    expect(screen.queryByText('Possibly already a contact:')).toBeNull()
  })
})
