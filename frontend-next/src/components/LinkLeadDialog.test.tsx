import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { HttpResponse } from 'msw'
import { describe, expect, test, vi } from 'vitest'
import { lead } from '../test/fixtures'
import { withQueryClient } from '../test/query'
import { http, server, testApi } from '../test/server'
import { LinkLeadDialog } from './LinkLeadDialog'

vi.mock('@tanstack/react-router', () => ({
  useRouteContext: () => ({ api: testApi() }),
}))

const match = (over: Partial<{ id: string; name: string; do_not_contact: boolean }> = {}) => ({
  id: 'org-1',
  name: 'Foo',
  domain: null,
  do_not_contact: false,
  matched_by: ['name' as const, 'domain' as const],
  ...over,
})

function setup(matches: ReturnType<typeof match>[]) {
  const bodies: unknown[] = []
  server.use(
    http.get('/leads/{lead_id}/organization-matches', () => HttpResponse.json(matches)),
    http.get('/organizations/', () =>
      HttpResponse.json({
        items: [{ id: 'org-9', name: 'Searched GmbH', domain: null }],
        total: 1,
        skip: 0,
        limit: 20,
      } as never),
    ),
    http.post('/leads/{lead_id}/link', async ({ request }) => {
      bodies.push(await request.json())
      return HttpResponse.json(lead({ promoted_organization_id: 'org-1' }))
    }),
  )
  const onLinked = vi.fn()
  const { wrapper } = withQueryClient()
  render(<LinkLeadDialog lead={lead()} isOpen onOpenChange={() => {}} onLinked={onLinked} />, { wrapper })
  return { bodies, onLinked }
}

describe('LinkLeadDialog', () => {
  test('a suggestion says why it matches and can be linked', async () => {
    const { bodies, onLinked } = setup([match()])
    const radio = await screen.findByRole('radio', { name: /Foo.*same name, domain/ })
    expect(screen.getByRole('button', { name: 'Link' })).toBeDisabled()
    await userEvent.click(radio)
    await userEvent.click(screen.getByRole('button', { name: 'Link' }))
    await waitFor(() => expect(onLinked).toHaveBeenCalled())
    expect(bodies).toEqual([{ organization_id: 'org-1' }])
  })

  test('any other organization can be searched for', async () => {
    const { bodies, onLinked } = setup([])
    await userEvent.click(await screen.findByRole('combobox', { name: 'Or search for another organization' }))
    await userEvent.click(await screen.findByRole('option', { name: /Searched GmbH/ }))
    await userEvent.click(screen.getByRole('button', { name: 'Link' }))
    await waitFor(() => expect(onLinked).toHaveBeenCalled())
    expect(bodies).toEqual([{ organization_id: 'org-9' }])
  })

  test('a do-not-contact suggestion cannot be chosen', async () => {
    setup([match({ do_not_contact: true })])
    expect(await screen.findByRole('radio', { name: /Foo/ })).toBeDisabled()
  })

  test('a refusal stays in the dialog', async () => {
    const { onLinked } = setup([match()])
    server.use(
      http.post('/leads/{lead_id}/link', ({ response }) =>
        response.untyped(HttpResponse.json({ detail: 'This candidate was already promoted' }, { status: 409 })),
      ),
    )
    await userEvent.click(await screen.findByRole('radio', { name: /Foo/ }))
    await userEvent.click(screen.getByRole('button', { name: 'Link' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('This candidate was already promoted')
    expect(onLinked).not.toHaveBeenCalled()
  })
})
