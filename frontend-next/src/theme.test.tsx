import { act, renderHook, waitFor } from '@testing-library/react'
import { HttpResponse } from 'msw'
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest'
import type { components } from './api/schema'
import { me } from './test/fixtures'
import { withQueryClient } from './test/query'
import { http, server, testApi } from './test/server'
import { applyTheme, useAppliedTheme, useSetTheme } from './theme'

type Me = components['schemas']['UserRead']

// jsdom has no matchMedia; useAppliedTheme watches the system's dark mode.
beforeEach(() => {
  vi.stubGlobal('matchMedia', (query: string) => ({
    matches: false,
    media: query,
    addEventListener: () => {},
    removeEventListener: () => {},
  }))
})

afterEach(() => {
  vi.unstubAllGlobals()
  delete document.documentElement.dataset.theme
})

// The preferences endpoint, held until `release()` so a test can look at the
// cache while the request is still on its way. Records each request body.
function preferencesEndpoint({ fail = false } = {}) {
  const bodies: unknown[] = []
  let release!: () => void
  const gate = new Promise<void>((resolve) => (release = resolve))
  const handler = http.put('/users/me/preferences', async ({ request, response }) => {
    const body = await request.json()
    bodies.push(body)
    await gate
    if (fail) return response.untyped(HttpResponse.json({ detail: 'boom' }, { status: 500 }))
    return response(200).json(me({ ui_theme: body.ui_theme ?? 'classic', name: 'Alice (server)' }))
  })
  return { handler, bodies, release }
}

function seeded(ui_theme: Me['ui_theme']) {
  const { queryClient, wrapper } = withQueryClient()
  queryClient.setQueryData<Me>(['me'], me({ ui_theme }))
  const cached = () => queryClient.getQueryData<Me>(['me'])
  return { queryClient, wrapper, cached }
}

describe('applyTheme', () => {
  test('sets the attribute on <html> and remembers it for the next load', () => {
    applyTheme('new')
    expect(document.documentElement.dataset.theme).toBe('new')
    expect(localStorage.getItem('tinycrm.theme')).toBe('new')

    applyTheme('classic')
    expect(document.documentElement.dataset.theme).toBe('classic')
    expect(localStorage.getItem('tinycrm.theme')).toBe('classic')
  })
})

describe('useSetTheme', () => {
  test('switches the cached account at once, then keeps what the server answers', async () => {
    const endpoint = preferencesEndpoint()
    server.use(endpoint.handler)
    const { wrapper, cached } = seeded('classic')
    const { result } = renderHook(() => useSetTheme(testApi()), { wrapper })

    act(() => result.current.mutate('new'))

    await waitFor(() => expect(cached()?.ui_theme).toBe('new'))
    expect(result.current.isPending).toBe(true)

    endpoint.release()
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(endpoint.bodies).toEqual([{ ui_theme: 'new' }])
    expect(cached()).toMatchObject({ ui_theme: 'new', name: 'Alice (server)' })
  })

  test('a failed save puts the old theme back and reports the error', async () => {
    const endpoint = preferencesEndpoint({ fail: true })
    server.use(endpoint.handler)
    const { wrapper, cached } = seeded('classic')
    const { result } = renderHook(() => useSetTheme(testApi()), { wrapper })

    act(() => result.current.mutate('new'))
    await waitFor(() => expect(cached()?.ui_theme).toBe('new'))

    endpoint.release()
    await waitFor(() => expect(result.current.isError).toBe(true))
    expect(cached()?.ui_theme).toBe('classic')
    expect(result.current.error).toBeTruthy()
  })
})

// One held response per request, in arrival order: `answer(i, ok)` lets the
// i-th request through with a 200 or a 500.
function queuedPreferencesEndpoint() {
  const bodies: { ui_theme?: Me['ui_theme'] | null }[] = []
  const answers: ((ok: boolean) => void)[] = []
  const handler = http.put('/users/me/preferences', async ({ request, response }) => {
    const body = await request.json()
    bodies.push(body)
    const ok = await new Promise<boolean>((resolve) => answers.push(resolve))
    if (!ok) return response.untyped(HttpResponse.json({ detail: 'boom' }, { status: 500 }))
    return response(200).json(me({ ui_theme: body.ui_theme ?? 'classic' }))
  })
  const answer = async (i: number, ok: boolean) => {
    await waitFor(() => expect(answers.length).toBeGreaterThan(i))
    answers[i](ok)
  }
  return { handler, bodies, answer }
}

describe('useSetTheme, clicked again while saving', () => {
  test('saves in click order, and the first answer does not undo the second click', async () => {
    const endpoint = queuedPreferencesEndpoint()
    server.use(endpoint.handler)
    const { queryClient, wrapper, cached } = seeded('classic')
    const { result } = renderHook(() => useSetTheme(testApi()), { wrapper })

    act(() => result.current.mutate('new'))
    await waitFor(() => expect(cached()?.ui_theme).toBe('new'))
    act(() => result.current.mutate('classic'))
    await waitFor(() => expect(cached()?.ui_theme).toBe('classic'))

    await endpoint.answer(0, true)
    await waitFor(() => expect(queryClient.isMutating()).toBe(1))
    expect(cached()?.ui_theme).toBe('classic')

    await endpoint.answer(1, true)
    await waitFor(() => expect(queryClient.isMutating()).toBe(0))
    expect(endpoint.bodies).toEqual([{ ui_theme: 'new' }, { ui_theme: 'classic' }])
    expect(cached()?.ui_theme).toBe('classic')
  })

  test('a failed first save leaves the second choice in place', async () => {
    const endpoint = queuedPreferencesEndpoint()
    server.use(endpoint.handler)
    const { queryClient, wrapper, cached } = seeded('classic')
    const { result } = renderHook(() => useSetTheme(testApi()), { wrapper })

    act(() => result.current.mutate('new'))
    act(() => result.current.mutate('classic'))
    act(() => result.current.mutate('new'))
    await waitFor(() => expect(cached()?.ui_theme).toBe('new'))

    await endpoint.answer(0, false)
    await endpoint.answer(1, true)
    await waitFor(() => expect(queryClient.isMutating()).toBe(1))
    expect(cached()?.ui_theme).toBe('new')

    await endpoint.answer(2, true)
    await waitFor(() => expect(queryClient.isMutating()).toBe(0))
    expect(cached()?.ui_theme).toBe('new')
  })

  test('when the last save fails, the look goes back to the last saved one', async () => {
    const endpoint = queuedPreferencesEndpoint()
    server.use(endpoint.handler)
    const { queryClient, wrapper, cached } = seeded('classic')
    const { result } = renderHook(() => useSetTheme(testApi()), { wrapper })

    act(() => result.current.mutate('new'))
    act(() => result.current.mutate('classic'))
    act(() => result.current.mutate('new'))
    await waitFor(() => expect(cached()?.ui_theme).toBe('new'))

    await endpoint.answer(0, false)
    await endpoint.answer(1, true)
    await endpoint.answer(2, false)
    await waitFor(() => expect(queryClient.isMutating()).toBe(0))
    // The server holds 'classic' from the second save.
    expect(cached()?.ui_theme).toBe('classic')
  })

  test('when every save fails, the account is fetched again and the stored look returns', async () => {
    const endpoint = queuedPreferencesEndpoint()
    let fetched = 0
    server.use(
      endpoint.handler,
      http.get('/users/me', ({ response }) => {
        fetched += 1
        return response(200).json(me({ ui_theme: 'classic' }))
      }),
    )
    const { queryClient, wrapper, cached } = seeded('classic')
    // useAppliedTheme observes the account, as the app shell does; only an
    // observed query is refetched by invalidation.
    const { result } = renderHook(
      () => {
        useAppliedTheme(testApi())
        return useSetTheme(testApi())
      },
      { wrapper },
    )

    // Two clicks in the same tick: neither save has a confirmed value to go back to.
    act(() => {
      result.current.mutate('new')
      result.current.mutate('classic')
      result.current.mutate('new')
    })
    await waitFor(() => expect(cached()?.ui_theme).toBe('new'))

    await endpoint.answer(0, false)
    await endpoint.answer(1, false)
    await endpoint.answer(2, false)
    await waitFor(() => expect(queryClient.isMutating()).toBe(0))
    await waitFor(() => expect(fetched).toBeGreaterThan(0))
    await waitFor(() => expect(cached()?.ui_theme).toBe('classic'))
  })
})

describe('useAppliedTheme', () => {
  test("applies the signed-in account's theme to the document", async () => {
    const { wrapper } = seeded('new')

    renderHook(() => useAppliedTheme(testApi()), { wrapper })

    await waitFor(() => expect(document.documentElement.dataset.theme).toBe('new'))
  })

  test('follows a change in the cached account', async () => {
    const { queryClient, wrapper } = seeded('new')
    renderHook(() => useAppliedTheme(testApi()), { wrapper })
    await waitFor(() => expect(document.documentElement.dataset.theme).toBe('new'))

    act(() => queryClient.setQueryData<Me>(['me'], me({ ui_theme: 'classic' })))

    await waitFor(() => expect(document.documentElement.dataset.theme).toBe('classic'))
  })
})
