import { QueryClientProvider } from '@tanstack/react-query'
import { createMemoryHistory, createRouter, RouterProvider } from '@tanstack/react-router'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { ReactNode } from 'react'
import { describe, expect, test, vi } from 'vitest'
import { routeTree } from './routeTree.gen'
import { me } from './test/fixtures'
import { withQueryClient } from './test/query'
import { http, server, testApi } from './test/server'

let token: string | null = 'token'

vi.mock('./components/AppShell', () => ({ AppShell: ({ children }: { children: ReactNode }) => <>{children}</> }))
vi.mock('./theme', async (importOriginal) => ({ ...(await importOriginal<object>()), useAppliedTheme: () => undefined }))
vi.mock('./token', async (importOriginal) => ({
  ...(await importOriginal<object>()),
  getToken: () => token,
  setTokens: () => {
    token = 'token'
  },
}))

vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener: () => undefined, removeEventListener: () => undefined }))

const scan = {
  id: '6f1c2b9e-0d55-4a43-9a7e-1d2f3a4b5c6d',
  status: 'ready' as const,
  created_at: '2026-12-22T09:00:00Z',
  contact_name: 'Ada Lovelace',
  organization_name: null,
  error: null,
}

function open(url: string) {
  server.use(
    http.get('/users/me', ({ response }) => response(200).json(me())),
    http.get('/business-cards/scans', ({ response }) => response(200).json([scan])),
    http.get('/business-cards/scans/{scan_id}', ({ response }) =>
      response(200).json({ id: scan.id, status: 'pending', created_at: scan.created_at, scan: null, error: null }),
    ),
  )
  const { queryClient } = withQueryClient()
  const history = createMemoryHistory({ initialEntries: [url] })
  const api = testApi()
  const router = createRouter({
    routeTree,
    history,
    context: { api, config: { apiUrl: 'http://api.test' }, queryClient } as never,
  })
  render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  )
  return { queryClient, history }
}

describe('card scan page', () => {
  test('"Back to the list" goes back instead of adding a second list', async () => {
    const { history } = open('/contacts/scan')
    await userEvent.click(await screen.findByRole('button', { name: 'Review' }, { timeout: 5000 }))
    await userEvent.click(await screen.findByRole('button', { name: 'Back to the list' }))
    expect(await screen.findByRole('button', { name: 'Review' })).toBeInTheDocument()
    // The entry the list was opened in, not a third one after the review.
    expect(history.location.state.__TSR_index).toBe(0)
  }, 20000)

  test('a review opened by its URL is replaced by the list', async () => {
    const { history } = open(`/contacts/scan?scan=${scan.id}`)
    await userEvent.click(await screen.findByRole('button', { name: 'Back to the list' }, { timeout: 5000 }))
    expect(await screen.findByRole('button', { name: 'Review' })).toBeInTheDocument()
    expect(history.length).toBe(1)
  }, 20000)

  test('signing in drops what was cached before', async () => {
    token = null
    server.use(
      http.post('/auth/jwt/login', ({ response }) =>
        response.untyped(Response.json({ access_token: 'a', refresh_token: 'r', token_type: 'bearer' })),
      ),
    )
    const { queryClient } = open('/login?redirect=%2Fcontacts%2Fscan')
    // Nothing on the next page asks for this, so only a clear removes it.
    queryClient.setQueryData(['left-behind'], 'Somebody Else')

    await userEvent.type(await screen.findByLabelText('Email', {}, { timeout: 5000 }), 'bob@example.com')
    await userEvent.type(screen.getByLabelText('Password'), 'secret')
    await userEvent.click(screen.getByRole('button', { name: 'Sign in' }))

    expect(await screen.findByRole('button', { name: 'Review' })).toBeInTheDocument()
    expect(queryClient.getQueryData(['left-behind'])).toBeUndefined()
  }, 20000)
})
