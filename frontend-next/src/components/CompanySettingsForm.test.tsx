import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, test } from 'vitest'
import type { CompanySettingsRead } from '../api/types'
import { meQuery } from '../auth'
import { me } from '../test/fixtures'
import { withQueryClient } from '../test/query'
import { http, server, testApi } from '../test/server'
import { CompanySettings, CompanySettingsForm } from './CompanySettingsForm'

const data: CompanySettingsRead = {
  firma: 'Beispiel GmbH',
  firmeninhaber: 'Erika Beispiel',
  tagline: 'Beratung',
  adresse_zeile1: 'Beispielweg 1',
  adresse_zeile2: '1010 Wien',
  ort_kurz: '1010 Wien',
  web: 'beispiel.example',
  gisa: '00000000',
  fn: 'FN 000000 a',
  gericht: 'Handelsgericht Wien',
  datenschutz_url: 'https://beispiel.example/privacy',
  datenschutz_hinweis: 'Eigener Hinweis.',
  datenschutz_hinweis_en: 'Own notice.',
}

const LABELS: Record<keyof CompanySettingsRead, string> = {
  firma: 'Company name',
  firmeninhaber: 'Owner',
  tagline: 'Tagline',
  adresse_zeile1: 'Address line 1',
  adresse_zeile2: 'Address line 2',
  ort_kurz: 'Short place (return line)',
  web: 'Website',
  gisa: 'GISA number',
  fn: 'Register number',
  gericht: 'Register court',
  datenschutz_url: 'Link',
  datenschutz_hinweis: 'German text',
  datenschutz_hinweis_en: 'English text',
}

const field = (name: string) => screen.getByRole('textbox', { name })

function renderForm(initial: CompanySettingsRead | null) {
  const { wrapper } = withQueryClient()
  render(<CompanySettingsForm api={testApi()} data={initial} cancel={null} />, { wrapper })
}

describe('CompanySettingsForm', () => {
  test('starts empty when nothing is saved and submits every field', async () => {
    const bodies: unknown[] = []
    server.use(
      http.put('/admin/company', async ({ response, request }) => {
        bodies.push(await request.json())
        return response(200).json(data)
      }),
    )
    renderForm(null)

    for (const [key, label] of Object.entries(LABELS)) {
      expect(field(label)).toHaveValue('')
      await userEvent.type(field(label), data[key as keyof CompanySettingsRead] as string)
    }
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Saved.'))
    expect(bodies).toEqual([data])
  }, 20000)

  test('shows a validation error without sending anything', async () => {
    renderForm({ ...data, firma: '' })

    await userEvent.click(screen.getByRole('button', { name: 'Save' }))

    expect(await screen.findByText('Required.')).toBeInTheDocument()
  })

  test('refuses a notice link with a space', async () => {
    renderForm({ ...data, datenschutz_url: 'https://beispiel.example/my privacy' })

    await userEvent.click(screen.getByRole('button', { name: 'Save' }))

    expect(await screen.findByText('Must not contain spaces, < or >.')).toBeInTheDocument()
  })

  test('tells a user who is not an admin so, without a request', () => {
    const api = testApi()
    const { queryClient, wrapper } = withQueryClient()
    queryClient.setQueryData(meQuery(api).queryKey, me({ is_superuser: false }))
    // No handler is registered: a request would fail the test.
    render(<CompanySettings api={api} cancel={null} />, { wrapper })

    expect(screen.getByText('Only an admin can change the company data.')).toBeInTheDocument()
    expect(screen.queryByRole('textbox')).toBeNull()
    expect(queryClient.isFetching()).toBe(0)
  })
})
