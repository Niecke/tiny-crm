import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef } from 'react'
import { type Api, unwrap } from './api/client'
import type { components } from './api/schema'
import { meQuery } from './auth'
import { useMediaQuery } from './useMediaQuery'

// The look of the app (#462), chosen per account on /account and stored on the
// user. Both looks share every component: the choice is a data-theme attribute
// on <html>, and styles.css swaps the design tokens under :root[data-theme='new'].
// This file and the switch on /account are the only theme-aware code.
export type UiTheme = components['schemas']['UserRead']['ui_theme']
type Me = components['schemas']['UserRead']

// Also read by public/theme-boot.js before the app loads, so a reload starts
// in the right look instead of flashing classic until /users/me arrives.
const STORAGE_KEY = 'tinycrm.theme'

export function applyTheme(theme: UiTheme) {
  const root = document.documentElement
  root.dataset.theme = theme
  try {
    localStorage.setItem(STORAGE_KEY, theme)
  } catch {
    // Storage blocked: the theme still applies, a reload just starts classic.
  }
  // The browser chrome on phones follows the sidebar colour.
  const sidebar = getComputedStyle(root).getPropertyValue('--color-sidebar').trim()
  if (sidebar) document.querySelector('meta[name="theme-color"]')?.setAttribute('content', sidebar)
}

// Keeps <html> in step with the signed-in account's choice. The system's dark
// mode is watched too: the new look has a dark variant, and the browser
// chrome colour has to follow it.
export function useAppliedTheme(api: Api) {
  const { data: me } = useQuery(meQuery(api))
  const dark = useMediaQuery('(prefers-color-scheme: dark)')
  const theme = me?.ui_theme
  useEffect(() => {
    if (theme) applyTheme(theme)
  }, [theme, dark])
}

// Switching looks. The cached account changes at once, which is what
// useAppliedTheme reacts to, so the app restyles before the request returns;
// a failed save puts the last saved look back.
//
// Clicking again while a save is on its way starts another save. The saves
// share a scope, so they reach the server one after another, in click order,
// and only the last pending one writes to the cache when it settles: an
// earlier one answering (or failing) must not undo the newer choice on screen.
const SAVE_KEY = ['me', 'ui_theme']

export function useSetTheme(api: Api) {
  const queryClient = useQueryClient()
  const key = meQuery(api).queryKey
  // The account as the server last confirmed it, to fall back to when the
  // last save of a burst fails.
  const saved = useRef<Me | undefined>(undefined)
  const isLast = () => queryClient.isMutating({ mutationKey: SAVE_KEY }) === 1

  return useMutation({
    mutationKey: SAVE_KEY,
    scope: { id: 'ui-theme' },
    mutationFn: (ui_theme: UiTheme) => unwrap(api.PUT('/users/me/preferences', { body: { ui_theme } })),
    onMutate: async (ui_theme) => {
      await queryClient.cancelQueries({ queryKey: key })
      const previous = queryClient.getQueryData<Me>(key)
      // The first save of a burst starts from what the server holds.
      if (isLast()) saved.current = previous
      if (previous) queryClient.setQueryData<Me>(key, { ...previous, ui_theme })
    },
    onError: () => {
      if (!isLast()) return
      if (saved.current) queryClient.setQueryData<Me>(key, saved.current)
      // Ask the server too: if no confirmed value was at hand, this still puts
      // the stored look back instead of leaving one the server never saved.
      void queryClient.invalidateQueries({ queryKey: key })
    },
    onSuccess: (me) => {
      saved.current = me
      if (isLast()) queryClient.setQueryData<Me>(key, me)
    },
  })
}
