import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { HttpResponse } from 'msw'
import { describe, expect, test, vi } from 'vitest'
import { deal, lead, sequenceTemplate } from '../test/fixtures'
import { withQueryClient } from '../test/query'
import { http, server, testApi } from '../test/server'
import { PromoteLeadDialog } from './PromoteLeadDialog'

vi.mock('@tanstack/react-router', () => ({
  useRouteContext: () => ({ api: testApi() }),
}))

const match = (over: Partial<{ id: string; name: string; do_not_contact: boolean }> = {}) => ({
  id: 'org-1',
  name: 'Foo',
  domain: null,
  do_not_contact: false,
  ...over,
})

function setup(matches: ReturnType<typeof match>[], templates = [sequenceTemplate()]) {
  const bodies: unknown[] = []
  server.use(
    http.get('/sequences/templates', () =>
      HttpResponse.json({ items: templates, total: templates.length, skip: 0, limit: 200 }),
    ),
    http.get('/leads/{lead_id}/organization-matches', () => HttpResponse.json(matches)),
    http.post('/leads/{lead_id}/promote', async ({ request }) => {
      bodies.push(await request.json())
      return HttpResponse.json({ lead: lead(), deal: deal() }, { status: 201 })
    }),
  )
  const onPromoted = vi.fn()
  const { wrapper } = withQueryClient()
  render(<PromoteLeadDialog lead={lead()} isOpen onOpenChange={() => {}} onPromoted={onPromoted} />, { wrapper })
  return { bodies, onPromoted }
}

describe('PromoteLeadDialog', () => {
  test('by default a new organization is created: no organization_id is sent', async () => {
    const { bodies, onPromoted } = setup([match()])
    await screen.findByText('Possibly already an organization:')
    await userEvent.click(screen.getByRole('button', { name: 'Promote' }))
    await waitFor(() => expect(onPromoted).toHaveBeenCalled())
    expect(bodies).toEqual([{ deal_title: 'Foo GmbH' }])
  })

  test('choosing a match sends its id', async () => {
    const { bodies, onPromoted } = setup([match()])
    await userEvent.click(await screen.findByRole('radio', { name: /Use Foo/ }))
    await userEvent.click(screen.getByRole('button', { name: 'Promote' }))
    await waitFor(() => expect(onPromoted).toHaveBeenCalled())
    expect(bodies).toEqual([{ deal_title: 'Foo GmbH', organization_id: 'org-1' }])
  })

  test('no sequence is started unless one is chosen', async () => {
    const { bodies, onPromoted } = setup([])
    expect(await screen.findByRole('button', { name: /Start sequence/ })).toHaveTextContent('None')
    await userEvent.click(screen.getByRole('button', { name: 'Promote' }))
    await waitFor(() => expect(onPromoted).toHaveBeenCalled())
    expect(bodies).toEqual([{ deal_title: 'Foo GmbH' }])
  })

  test('a chosen sequence is started with the promote', async () => {
    const { bodies, onPromoted } = setup([])
    await userEvent.click(await screen.findByRole('button', { name: /Start sequence/ }))
    await userEvent.click(await screen.findByRole('option', { name: 'Letter + LinkedIn' }))
    await userEvent.click(screen.getByRole('button', { name: 'Promote' }))
    await waitFor(() => expect(onPromoted).toHaveBeenCalled())
    expect(bodies).toEqual([{ deal_title: 'Foo GmbH', sequence_template_id: 'template-1' }])
  })

  test('there is no choice when there are no sequences', async () => {
    setup([], [])
    await screen.findByRole('button', { name: 'Promote' })
    expect(screen.queryByRole('button', { name: /Start sequence/ })).not.toBeInTheDocument()
  })

  test('a do-not-contact match cannot be chosen', async () => {
    setup([match({ do_not_contact: true })])
    expect(await screen.findByRole('radio', { name: /Use Foo/ })).toBeDisabled()
  })

  test('a refusal stays in the dialog and nothing is reported as promoted', async () => {
    const { onPromoted } = setup([])
    server.use(
      http.post('/leads/{lead_id}/promote', ({ response }) =>
        response.untyped(HttpResponse.json({ detail: 'This candidate was already promoted' }, { status: 409 })),
      ),
    )
    await userEvent.click(screen.getByRole('button', { name: 'Promote' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('This candidate was already promoted')
    expect(onPromoted).not.toHaveBeenCalled()
  })
})
