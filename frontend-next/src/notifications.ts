import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useRef } from 'react'
import { type Api, ApiError, unwrap } from './api/client'
import type { components } from './api/schema'
import { meQuery } from './auth'

// The account's mail and Slack choices (#550): where the weekday briefing goes,
// and whether it and the Monday outreach digest are sent at all. Stored on the
// user with the theme, through the same PUT /users/me/preferences.
type Me = components['schemas']['UserRead']
export type BriefingChannel = Me['briefing_channel']
export type Preferences = Partial<Pick<Me, 'briefing_channel' | 'briefing_enabled' | 'weekly_digest_enabled'>>

export const CHANNELS: { value: BriefingChannel; label: string }[] = [
  { value: 'email', label: 'Email' },
  { value: 'slack', label: 'Slack' },
  { value: 'both', label: 'Both' },
]

// Saving a choice. The cached account changes at once, so the switch moves
// before the request returns; a failed save puts the last saved account back.
// Like useSetTheme, the saves share a scope and reach the server one after
// another, and only the last pending one writes to the cache when it settles.
const SAVE_KEY = ['me', 'notifications']

export function useSetPreferences(api: Api) {
  const queryClient = useQueryClient()
  const key = meQuery(api).queryKey
  // The account as the server last confirmed it, to fall back to when the last
  // save of a burst fails.
  const saved = useRef<Me | undefined>(undefined)
  const isLast = () => queryClient.isMutating({ mutationKey: SAVE_KEY }) === 1

  return useMutation({
    mutationKey: SAVE_KEY,
    scope: { id: 'notification-preferences' },
    mutationFn: (changes: Preferences) => unwrap(api.PUT('/users/me/preferences', { body: changes })),
    onMutate: async (changes) => {
      await queryClient.cancelQueries({ queryKey: key })
      const previous = queryClient.getQueryData<Me>(key)
      if (isLast()) saved.current = previous
      if (previous) queryClient.setQueryData<Me>(key, { ...previous, ...changes })
      return { previous }
    },
    onError: (_error, _changes, context) => {
      if (!isLast()) return
      const back = saved.current ?? context?.previous
      if (back) queryClient.setQueryData<Me>(key, back)
      void queryClient.invalidateQueries({ queryKey: key })
    },
    onSuccess: (me) => {
      saved.current = me
      if (isLast()) queryClient.setQueryData<Me>(key, me)
    },
  })
}

export type SendNowKind = 'briefing' | 'digest'

// "Send now": queues the same worker task the schedule uses. The answer is
// "queued", not "sent" — the worker sends it, and a failure is a failed job on
// the System page.
export function useSendNow(api: Api, kind: SendNowKind) {
  return useMutation({
    mutationFn: () =>
      unwrap(kind === 'briefing' ? api.POST('/users/me/briefing/send') : api.POST('/users/me/digest/send')),
  })
}

// What a failed "Send now" says. The API's own words are codes.
export function sendNowError(error: Error): string {
  if (error instanceof ApiError) {
    const detail = typeof error.detail === 'string' ? error.detail : ''
    // Its own cooldown only: any other 429 says itself what happened.
    if (detail === 'SEND_NOW_TOO_SOON') return 'Sent a moment ago. Try again in a minute.'
    if (detail.startsWith('MAIL_NOT_CONFIGURED')) return 'Mail is not set up on this server.'
    if (detail.startsWith('SLACK_NOT_CONFIGURED')) return 'Slack is not set up on this server.'
    if (error.status === 503) return 'The job queue is not reachable. Try again shortly.'
  }
  return error.message
}
