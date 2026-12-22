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

type Reason = 'firmenbuch' | 'name' | 'domain'
const match = (
  over: Partial<{ id: string; name: string; do_not_contact: boolean; matched_by: Reason[] }> = {},
) => ({
  id: 'org-1',
  name: 'Foo',
  domain: null,
  do_not_contact: false,
  // A domain alone never preselects anything.
  matched_by: ['domain'] as Reason[],
  ...over,
})

function setup(matches: ReturnType<typeof match>[], templates = [sequenceTemplate()]) {
  const bodies: unknown[] = []
  const linkBodies: unknown[] = []
  server.use(
    http.get('/sequences/templates', () =>
      HttpResponse.json({ items: templates, total: templates.length, skip: 0, limit: 200 }),
    ),
    http.get('/leads/{lead_id}/organization-matches', () => HttpResponse.json(matches)),
    http.post('/leads/{lead_id}/link', async ({ request }) => {
      linkBodies.push(await request.json())
      return HttpResponse.json(lead({ promoted_organization_id: 'org-1' }))
    }),
    http.post('/leads/{lead_id}/promote', async ({ request }) => {
      bodies.push(await request.json())
      return HttpResponse.json({ lead: lead(), deal: deal() }, { status: 201 })
    }),
  )
  const onPromoted = vi.fn()
  const onLinked = vi.fn()
  const { wrapper } = withQueryClient()
  render(<PromoteLeadDialog lead={lead()} isOpen onOpenChange={() => {}} onPromoted={onPromoted} onLinked={onLinked} />, { wrapper })
  return { bodies, linkBodies, onPromoted, onLinked }
}

describe('PromoteLeadDialog', () => {
  test('with only a domain match a new organization is created: no organization_id is sent', async () => {
    const { bodies, onPromoted } = setup([match()])
    await screen.findByText('Possibly already an organization:')
    await userEvent.click(screen.getByRole('button', { name: 'Promote' }))
    await waitFor(() => expect(onPromoted).toHaveBeenCalled())
    expect(bodies).toEqual([{ deal_title: 'Foo GmbH' }])
  })

  test('a name match is preselected as a link: no new deal, /link is called', async () => {
    const { bodies, linkBodies, onPromoted, onLinked } = setup([match({ matched_by: ['name'] })])
    expect(await screen.findByRole('radio', { name: /Link to Foo \(no new deal\)/ })).toBeChecked()
    expect(screen.queryByLabelText('Deal title')).toBeNull()
    await userEvent.click(screen.getByRole('button', { name: 'Link' }))
    await waitFor(() => expect(onLinked).toHaveBeenCalled())
    expect(linkBodies).toEqual([{ organization_id: 'org-1' }])
    expect(bodies).toEqual([])
    expect(onPromoted).not.toHaveBeenCalled()
  })

  test('a Firmenbuch match is preselected too', async () => {
    setup([match({ matched_by: ['firmenbuch'] })])
    expect(await screen.findByRole('radio', { name: /Link to Foo/ })).toBeChecked()
  })

  test('a name match can still get a new draft deal at it', async () => {
    const { bodies, onPromoted } = setup([match({ matched_by: ['name'] })])
    await userEvent.click(await screen.findByRole('radio', { name: /Use Foo with a new draft deal/ }))
    await userEvent.click(screen.getByRole('button', { name: 'Promote' }))
    await waitFor(() => expect(onPromoted).toHaveBeenCalled())
    expect(bodies).toEqual([{ deal_title: 'Foo GmbH', organization_id: 'org-1' }])
  })

  test('creating a new organization stays possible after a name match', async () => {
    const { bodies, onPromoted } = setup([match({ matched_by: ['name'] })])
    await userEvent.click(await screen.findByRole('radio', { name: 'Create new organization' }))
    await userEvent.click(screen.getByRole('button', { name: 'Promote' }))
    await waitFor(() => expect(onPromoted).toHaveBeenCalled())
    expect(bodies).toEqual([{ deal_title: 'Foo GmbH' }])
  })

  test('choosing a match sends its id', async () => {
    const { bodies, onPromoted } = setup([match()])
    await userEvent.click(await screen.findByRole('radio', { name: /Use Foo with a new draft deal/ }))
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

  test('linking creates no deal, so a sequence picked before is neither offered nor sent', async () => {
    const { bodies, linkBodies, onLinked } = setup([match()])
    await userEvent.click(await screen.findByRole('button', { name: /Start sequence/ }))
    await userEvent.click(await screen.findByRole('option', { name: 'Letter + LinkedIn' }))
    await userEvent.click(screen.getByRole('radio', { name: /Link to Foo/ }))
    expect(screen.queryByRole('button', { name: /Start sequence/ })).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Link' }))
    await waitFor(() => expect(onLinked).toHaveBeenCalled())
    expect(linkBodies).toEqual([{ organization_id: 'org-1' }])
    expect(bodies).toEqual([])
  })

  test('there is no choice when there are no sequences', async () => {
    setup([], [])
    await screen.findByRole('button', { name: 'Promote' })
    expect(screen.queryByRole('button', { name: /Start sequence/ })).not.toBeInTheDocument()
  })

  test('a do-not-contact match cannot be chosen', async () => {
    setup([match({ do_not_contact: true })])
    expect(await screen.findByRole('radio', { name: /Use Foo with a new draft deal/ })).toBeDisabled()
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
