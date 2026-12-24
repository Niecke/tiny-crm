import { render, screen } from '@testing-library/react'
import { describe, expect, test, vi } from 'vitest'
import type { RecordRetention } from '../api/types'
import { formatDay } from '../format'
import { withQueryClient } from '../test/query'
import { http, server, testApi } from '../test/server'
import { RetentionFact } from './RetentionFact'

vi.mock('@tanstack/react-router', () => ({
  Link: ({ children, to }: { children: React.ReactNode; to: string }) => <a href={to}>{children}</a>,
}))

function show(retention: Partial<RecordRetention>) {
  server.use(
    http.get('/contacts/{contact_id}/retention', ({ response }) =>
      response(200).json({
        status: 'scheduled',
        reasons: [],
        last_contact_on: '2027-03-12',
        due_on: '2029-03-12',
        ...retention,
      }),
    ),
  )
  const { wrapper } = withQueryClient()
  render(<RetentionFact api={testApi()} kind="contact" id="contact-1" />, { wrapper })
}

describe('RetentionFact', () => {
  test.each<[Partial<RecordRetention>, string]>([
    [{ status: 'scheduled' }, `Due for deletion on ${formatDay('2029-03-12')}, 2 years after the last contact`],
    [{ status: 'approved' }, 'Being deleted'],
    [{ status: 'kept', reasons: ['keep_flag', 'won_deal'] }, 'Kept: marked as keep, won deal'],
    [{ status: 'not_outreach' }, 'Not outreach data'],
  ])('says %o', async (retention, text) => {
    show(retention)
    expect(await screen.findByText(text)).toBeInTheDocument()
  })

  test('links a due record to the review list', async () => {
    show({ status: 'due' })
    const link = await screen.findByRole('link', { name: 'Due for deletion, waiting for your approval' })
    expect(link).toHaveAttribute('href', '/retention')
  })
})
