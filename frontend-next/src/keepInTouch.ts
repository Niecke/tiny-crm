import { keepPreviousData, type QueryClient, queryOptions, useMutation, useQueryClient } from '@tanstack/react-query'
import { type Api, unwrap } from './api/client'
import type { KeepInTouchRead } from './api/types'
import { invalidateContacts, PAGE_SIZE } from './contacts'

// Who is due to hear from me, and who is worth waking up (#551). The rules are
// the server's (backend/app/keep_in_touch.py); this only shows them.
export const keepInTouchQuery = (api: Api, page = 1) =>
  queryOptions({
    queryKey: ['keep-in-touch', 'list', page],
    queryFn: () =>
      unwrap(api.GET('/keep-in-touch/', { params: { query: { skip: (page - 1) * PAGE_SIZE, limit: PAGE_SIZE } } })),
    placeholderData: keepPreviousData,
  })

// The interval a contact can be given. The server takes any 1–730; these are
// what the form and the bulk dialog offer.
export const intervalPresets: { value: number; label: string }[] = [
  { value: 30, label: '30 days' },
  { value: 90, label: '90 days' },
  { value: 180, label: '180 days' },
  { value: 365, label: '365 days' },
]

// What a customer or partner gets (the server applies it too).
export const DEFAULT_INTERVAL_DAYS = 90

// The form's select options: Off, the presets and, when the contact has an
// interval that is not one of them, that value too, so saving does not lose it.
// The empty value is "Off", for a Select that has no emptyLabel of its own.
export function intervalOptions(current: number | null | undefined): { value: string; label: string }[] {
  const options = intervalPresets.map((p) => ({ value: String(p.value), label: p.label }))
  if (current != null && !intervalPresets.some((p) => p.value === current)) {
    options.push({ value: String(current), label: `${current} days` })
    options.sort((a, b) => Number(a.value) - Number(b.value))
  }
  return [{ value: '', label: 'Off' }, ...options]
}

export const intervalText = (days: number | null | undefined) => (days == null ? 'Off' : `Every ${days} days`)

// Why a row is on the list, in a sentence. The reactivation reasons name the
// deal or project so the row says what to bring up.
export function reasonText(row: KeepInTouchRead, reason: KeepInTouchRead['reasons'][number]): string {
  switch (reason) {
    case 'interval':
      return row.contact.keep_in_touch_days ? `No contact for ${row.contact.keep_in_touch_days} days` : 'Interval has run out'
    case 'revisit_deal':
      return row.lost_deal ? `Lost deal “${row.lost_deal.title}” is due for a second look` : 'Lost deal is due for a second look'
    case 'completed_project':
      return row.project ? `Project “${row.project.name}” ended and it has gone quiet` : 'Project ended and it has gone quiet'
  }
}

// A reactivation is a reason that needs no interval.
export const isReactivation = (row: KeepInTouchRead) => row.reasons.some((r) => r !== 'interval')

export const daysQuietText = (days: number) => (days === 1 ? '1 day' : `${days} days`)

// A list write changes this list (invalidateContacts covers it), the contact (it carries the dates) and the
// briefing and dashboard counts.
const invalidateAfterWrite = (queryClient: QueryClient) =>
  Promise.all([
    queryClient.invalidateQueries({ queryKey: ['briefing'] }),
    queryClient.invalidateQueries({ queryKey: ['metrics'] }),
    invalidateContacts(queryClient),
  ])

export function useSnooze(api: Api) {
  const queryClient = useQueryClient()
  const mutation = useMutation({
    mutationFn: (contactId: string) =>
      unwrap(api.POST('/keep-in-touch/{contact_id}/snooze', { params: { path: { contact_id: contactId } }, body: { days: 30 } })),
    onSuccess: () => invalidateAfterWrite(queryClient),
  })
  return { snooze: mutation.mutate, pendingId: mutation.isPending ? mutation.variables : undefined, error: mutation.error }
}

export function useStop(api: Api) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (contactId: string) =>
      unwrap(api.POST('/keep-in-touch/{contact_id}/stop', { params: { path: { contact_id: contactId } } })),
    onSuccess: () => invalidateAfterWrite(queryClient),
  })
}

// The interval for every contact carrying all of `tags`; null switches it off.
export function useBulkInterval(api: Api) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (body: { tags: string[]; keep_in_touch_days: number | null }) =>
      unwrap(api.POST('/keep-in-touch/bulk', { body })),
    onSuccess: () => invalidateAfterWrite(queryClient),
  })
}
