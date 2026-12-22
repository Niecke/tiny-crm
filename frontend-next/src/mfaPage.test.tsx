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

vi.mock('./components/AppShell', () => ({ AppShell: ({ children }: { children: ReactNode }) => <>{children}</> }))
vi.mock('./theme', async (importOriginal) => ({ ...(await importOriginal<object>()), useAppliedTheme: () => undefined }))
vi.mock('./token', async (importOriginal) => ({ ...(await importOriginal<object>()), getToken: () => 'token' }))

vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener: () => undefined, removeEventListener: () => undefined }))

async function startSetup(password: 'right' | 'wrong') {
  const bodies: unknown[] = []
  server.use(
    http.get('/users/me', ({ response }) => response(200).json(me())),
    http.post('/users/me/mfa/setup', ({ response }) =>
      response(200).json({ secret: 'JBSWY3DPEHPK3PXP', otpauth_uri: 'otpauth://totp/tinyCRM:a?secret=JBSWY3DPEHPK3PXP' }),
    ),
    http.post('/users/me/mfa/confirm', async ({ request, response }) => {
      bodies.push(await request.json())
      return password === 'right'
        ? response(200).json({ recovery_codes: ['aaaa-bbbb'] })
        : response.untyped(Response.json({ detail: 'PASSWORD_INCORRECT' }, { status: 400 }))
    }),
  )
  const { queryClient } = withQueryClient()
  const router = createRouter({
    routeTree,
    history: createMemoryHistory({ initialEntries: ['/account/mfa'] }),
    context: { api: testApi(), config: { apiUrl: 'http://api.test' }, queryClient } as never,
  })
  render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  )
  await userEvent.click(await screen.findByRole('button', { name: 'Set up two-factor sign-in' }, { timeout: 5000 }))
  await userEvent.type(await screen.findByLabelText('Authentication code'), '123456')
  return { bodies }
}

describe('two-factor setup', () => {
  test('sends the password with the code, then shows the recovery codes', async () => {
    const { bodies } = await startSetup('right')
    await userEvent.type(screen.getByLabelText('Password'), 'my password')
    await userEvent.click(screen.getByRole('button', { name: 'Turn on' }))
    expect(await screen.findByText('aaaa-bbbb')).toBeInTheDocument()
    expect(bodies).toEqual([{ password: 'my password', code: '123456' }])
  }, 20000)

  test('asks for the password and sends nothing without it', async () => {
    const { bodies } = await startSetup('right')
    await userEvent.click(screen.getByRole('button', { name: 'Turn on' }))
    expect(await screen.findByText('Enter your password.')).toBeInTheDocument()
    expect(bodies).toEqual([])
  }, 20000)

  test('says when the password is wrong and keeps the QR code step', async () => {
    await startSetup('wrong')
    await userEvent.type(screen.getByLabelText('Password'), 'not it')
    await userEvent.click(screen.getByRole('button', { name: 'Turn on' }))
    expect(await screen.findByText('The password is not correct.')).toBeInTheDocument()
    expect(screen.getByLabelText('Authentication code')).toBeInTheDocument()
  }, 20000)
})
