import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { HttpResponse } from 'msw'
import { describe, expect, test } from 'vitest'
import { withQueryClient } from '../test/query'
import { http, server, testApi } from '../test/server'
import { LetterSenderForm } from './LetterSenderForm'

const data = {
  inhaber: 'Erika Beispiel',
  rolle: 'Geschäftsführung',
  email: 'office@beispiel.example',
  termin_url: 'https://beispiel.example/termin',
}

const field = (name: string) => screen.getByRole('textbox', { name })

function renderForm(initial: typeof data | null) {
  const { wrapper } = withQueryClient()
  render(<LetterSenderForm api={testApi()} data={initial} cancel={null} />, { wrapper })
}

describe('LetterSenderForm', () => {
  test('starts empty when nothing is saved and submits every field', async () => {
    const bodies: unknown[] = []
    server.use(
      http.put('/users/me/letter-sender', async ({ request, response }) => {
        const body = await request.json()
        bodies.push(body)
        return response(200).json(body)
      }),
    )
    renderForm(null)

    for (const name of ['Name', 'Role', 'E-mail', 'Booking link']) expect(field(name)).toHaveValue('')
    await userEvent.type(field('Name'), data.inhaber)
    await userEvent.type(field('Role'), data.rolle)
    await userEvent.type(field('E-mail'), data.email)
    await userEvent.type(field('Booking link'), data.termin_url)
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Saved.'))
    expect(bodies).toEqual([data])
  })

  test('shows a validation error without sending anything', async () => {
    renderForm({ ...data, termin_url: 'javascript:alert(1)' })

    await userEvent.click(screen.getByRole('button', { name: 'Save' }))

    expect(await screen.findByText('Must start with http:// or https://.')).toBeInTheDocument()
  })

  test("shows the API's refusal at its field", async () => {
    server.use(
      http.put('/users/me/letter-sender', ({ response }) =>
        response.untyped(
          HttpResponse.json(
            { detail: [{ loc: ['body', 'rolle'], msg: 'Value error, must be a single line' }] },
            { status: 422 },
          ),
        ),
      ),
    )
    renderForm(data)

    await userEvent.click(screen.getByRole('button', { name: 'Save' }))

    expect(await screen.findByText('must be a single line')).toBeInTheDocument()
    expect(screen.queryByRole('alert')).toBeNull()
  })
})
