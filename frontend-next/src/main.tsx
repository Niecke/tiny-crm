import { MutationCache, QueryCache, QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createRouter, RouterProvider } from '@tanstack/react-router'
import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { ApiError, createApi } from './api/client'
import { loadConfig } from './config'
import { releaseSession } from './session'
import { routeTree } from './routeTree.gen'
// The new look's typeface (#462), bundled: the CSP allows fonts from 'self' only.
import '@fontsource-variable/inter'
import './styles.css'

const config = await loadConfig()
const api = createApi(config.apiUrl)

// A session that ends (signed out, a password change on another device, idle
// too long) shows up as a 401 on whatever request comes next — an expired
// access token alone never does, the API client renews it. The client has
// already dropped the tokens; this sends the user to /login and back here.
function onAuthError(err: unknown) {
  if (!(err instanceof ApiError) || err.status !== 401) return
  const { location } = router.state
  if (location.pathname === '/login') return
  // Released after the protected page has unmounted, as at sign-out.
  void router.navigate({ to: '/login', search: { redirect: location.href } }).then(() => releaseSession(queryClient))
}

const queryClient = new QueryClient({
  queryCache: new QueryCache({ onError: onAuthError }),
  mutationCache: new MutationCache({ onError: onAuthError }),
  defaultOptions: {
    queries: {
      // A 4xx will not change on retry; only network and server errors might.
      retry: (failureCount, err) =>
        !(err instanceof ApiError && err.status >= 400 && err.status < 500) && failureCount < 3,
    },
  },
})

const router = createRouter({
  routeTree,
  context: { api, config, queryClient },
  // Route loaders go through the query cache, so the router's own cache would
  // only hold a second, staler copy of the same data.
  defaultPreloadStaleTime: 0,
})

declare module '@tanstack/react-router' {
  interface Register {
    router: typeof router
  }
  // A one-line message for the page navigated to — what an action just did
  // ("Jane Doe is a lead"). History state, so it is gone on reload.
  interface HistoryState {
    flash?: string
    // The card scan review was opened from the list of scans.
    fromScanList?: boolean
  }
}

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>
  </StrictMode>,
)
