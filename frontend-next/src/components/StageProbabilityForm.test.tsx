import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, test } from 'vitest'
import type { StageProbabilityRead } from '../api/types'
import { withQueryClient } from '../test/query'
import { http, server, testApi } from '../test/server'
import { StageProbabilityForm } from './StageProbabilityForm'

const rows: StageProbabilityRead[] = [
  { stage: 'lead', probability: 10, is_default: true, repo_default: 10 },
  { stage: 'qualified', probability: 25, is_default: true, repo_default: 25 },
  { stage: 'proposal', probability: 60, is_default: false, repo_default: 50 },
  { stage: 'negotiation', probability: 75, is_default: true, repo_default: 75 },
]

describe('StageProbabilityForm', () => {
  test('shows each stage with its starting value and submits all four', async () => {
    const bodies: unknown[] = []
    server.use(
      http.put('/deals/stage-probabilities', async ({ request, response }) => {
        const body = await request.json()
        bodies.push(body)
        return response(200).json(
          rows.map((r) => {
            const sent = body.find((b) => b.stage === r.stage)?.probability ?? r.probability
            return { ...r, probability: sent, is_default: sent === r.repo_default }
          }),
        )
      }),
    )
    const { wrapper } = withQueryClient()
    render(<StageProbabilityForm api={testApi()} rows={rows} cancel={null} />, { wrapper })

    expect(screen.getByText('Starting value 50%, changed.')).toBeInTheDocument()
    expect(screen.getByText('Starting value 10%.')).toBeInTheDocument()

    const lead = screen.getByRole('textbox', { name: 'Lead (%)' })
    await userEvent.clear(lead)
    await userEvent.type(lead, '5')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Saved.'))
    expect(bodies).toEqual([
      [
        { stage: 'lead', probability: 5 },
        { stage: 'qualified', probability: 25 },
        { stage: 'proposal', probability: 60 },
        { stage: 'negotiation', probability: 75 },
      ],
    ])
  })

  test('rejects a value above 100 without sending anything', async () => {
    const { wrapper } = withQueryClient()
    render(<StageProbabilityForm api={testApi()} rows={rows} cancel={null} />, { wrapper })

    const lead = screen.getByRole('textbox', { name: 'Lead (%)' })
    await userEvent.clear(lead)
    await userEvent.type(lead, '150')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))

    expect(await screen.findByText('A whole percentage from 0 to 100.')).toBeInTheDocument()
  })
})
