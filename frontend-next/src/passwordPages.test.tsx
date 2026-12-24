import { QueryClientProvider } from '@tanstack/react-query'
import { createMemoryHistory, createRouter, RouterProvider } from '@tanstack/react-router'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, test, vi } from 'vitest'
import { routeTree } from './routeTree.gen'
import { withQueryClient } from './test/query'
import { http, server, testApi } from './test/server'

vi.mock('./theme', async (importOriginal) => ({ ...(await importOriginal<object>()), useAppliedTheme: () => undefined }))

vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener: () => undefined, removeEventListener: () => undefined }))

const TOO_MANY = 'Too many requests. Try again in 42 seconds.'

const tooMany = () => Response.json({ detail: TOO_MANY }, { status: 429 })

function open(path: string) {
  const { queryClient } = withQueryClient()
  const router = createRouter({
    routeTree,
    history: createMemoryHistory({ initialEntries: [path] }),
    context: { api: testApi(), config: { apiUrl: 'http://api.test' }, queryClient } as never,
  })
  render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  )
}

describe('the password pages over a rate limit', () => {
  test('forgot password shows what the server says', async () => {
    server.use(http.post('/auth/forgot-password', ({ response }) => response.untyped(tooMany())))
    open('/forgot-password')

    await userEvent.type(await screen.findByLabelText('Email', {}, { timeout: 5000 }), 'a@example.com')
    await userEvent.click(screen.getByRole('button', { name: 'Send link' }))

    expect(await screen.findByRole('alert')).toHaveTextContent(TOO_MANY)
  }, 20000)

  test('reset password shows what the server says', async () => {
    window.location.hash = '#token=abc'
    server.use(http.post('/auth/reset-password', ({ response }) => response.untyped(tooMany())))
    open('/reset-password')

    await userEvent.type(await screen.findByLabelText('New password', {}, { timeout: 5000 }), 'a-fresh-secret')
    await userEvent.type(screen.getByLabelText('Confirm password'), 'a-fresh-secret')
    await userEvent.click(screen.getByRole('button', { name: 'Set password' }))

    expect(await screen.findByRole('alert')).toHaveTextContent(TOO_MANY)
    window.location.hash = ''
  }, 20000)
})
