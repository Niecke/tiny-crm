import type { CalendarDate } from '@internationalized/date'
import { keepPreviousData, type QueryClient, queryOptions, useMutation, useQueryClient } from '@tanstack/react-query'
import { type Api, unwrap } from './api/client'
import type { InteractionCreate, InteractionRead } from './api/types'
import { PAGE_SIZE } from './contacts'
import { invalidateDeals } from './deals'
import { invalidateTags } from './tags'
import { useToggleKey, usePendingId } from './useToggleKey'

type Kind = NonNullable<InteractionCreate['kind']>

// In the Flutter app's order and words ("Mail" for email).
export const kindOptions: { value: Kind; label: string }[] = [
  { value: 'call', label: 'Call' },
  { value: 'meeting', label: 'Meeting' },
  { value: 'event', label: 'Event' },
  { value: 'email', label: 'Mail' },
  { value: 'letter', label: 'Letter' },
  { value: 'note', label: 'Note' },
  { value: 'other', label: 'Other' },
]

// Outreach that waits for an answer: logging one can schedule its follow-up
// task (#254), and sending one moves a linked draft deal to lead.
export const outboundKinds: readonly string[] = ['letter', 'email']

export const kindLabel = (kind: string) => kindOptions.find((o) => o.value === kind)?.label ?? kind

export type Direction = NonNullable<InteractionCreate['direction']>

// Who started it (#135). Entries from before the field read as outbound.
export const directionOptions: { value: Direction; label: string }[] = [
  { value: 'outbound', label: 'Outbound' },
  { value: 'inbound', label: 'Inbound' },
  { value: 'internal', label: 'Internal' },
]

const arrows: Record<Direction, string> = { outbound: '→', inbound: '←', internal: '↔' }

export const directionLabel = (dir: string) => directionOptions.find((o) => o.value === dir)?.label ?? dir
export const directionArrow = (dir: string) => arrows[dir as Direction] ?? arrows.outbound

// Planned: in the future. Overdue: planned for a time that has passed, and not
// marked as happened.
export const isPlanned = (i: Pick<InteractionRead, 'occurred_at'>, now: number) => Date.parse(i.occurred_at) > now
export const isOverdueInteraction = (i: Pick<InteractionRead, 'occurred_at' | 'done'>, now: number) =>
  !i.done && Date.parse(i.occurred_at) <= now

export type InteractionFilters = {
  q?: string
  kind?: Kind
  direction?: Direction
  // Only interactions carrying every one of these, picked from GET /tags (#15).
  tags?: string[]
  archived?: boolean
  unlinked?: boolean
  page?: number
}

// The two halves of the activity screen. Planned is soonest first, the log
// newest first — the API orders each that way when `upcoming` is set.
export const interactionsQuery = (
  api: Api,
  upcoming: boolean,
  { q, kind, direction, tags, archived, unlinked, page = 1 }: InteractionFilters,
) =>
  queryOptions({
    queryKey: ['interactions', 'list', upcoming, { q, kind, direction, tags, archived, unlinked, page }],
    queryFn: () =>
      unwrap(
        api.GET('/interactions/', {
          params: {
            query: {
              search: q || undefined,
              kind,
              direction,
              tag: tags?.length ? tags : undefined,
              upcoming,
              archived: archived || undefined,
              unlinked: unlinked || undefined,
              skip: (page - 1) * PAGE_SIZE,
              limit: PAGE_SIZE,
            },
          },
        }),
      ),
    placeholderData: keepPreviousData,
  })

export const interactionQuery = (api: Api, id: string) =>
  queryOptions({
    queryKey: ['interactions', 'detail', id],
    queryFn: () =>
      unwrap(api.GET('/interactions/{interaction_id}', { params: { path: { interaction_id: id } } })),
  })

export type InteractionLink = { contact_id?: string; organization_id?: string; deal_id?: string; project_id?: string }

// Everything logged with one record, newest first, planned entries included.
export const linkedInteractionsQuery = (api: Api, link: InteractionLink, page = 1) =>
  queryOptions({
    queryKey: ['interactions', 'linked', link, page],
    queryFn: () =>
      unwrap(
        api.GET('/interactions/', { params: { query: { ...link, skip: (page - 1) * PAGE_SIZE, limit: PAGE_SIZE } } }),
      ),
    placeholderData: keepPreviousData,
  })

// An organization's Interactions tab (#691): also what is logged only on one of
// its contacts.
export const organizationInteractionsQuery = (api: Api, organizationId: string, page = 1) =>
  queryOptions({
    queryKey: ['interactions', 'by-organization', organizationId, page],
    queryFn: () =>
      unwrap(
        api.GET('/interactions/', {
          params: {
            query: {
              organization_id: organizationId,
              include_contacts: true,
              skip: (page - 1) * PAGE_SIZE,
              limit: PAGE_SIZE,
            },
          },
        }),
      ),
    placeholderData: keepPreviousData,
  })

// The Monday of the week `date` is in, for the week view (InteractionWeek).
export const startOfWeekMonday = (date: CalendarDate) => {
  const weekday = new Date(Date.UTC(date.year, date.month - 1, date.day)).getUTCDay()
  return date.subtract({ days: (weekday + 6) % 7 })
}

// One calendar window, as the dashboard's month grid wants it. Bounds are
// inclusive ISO instants. The API caps a page at 200, so a busy window is
// fetched page by page rather than silently cut short.
export const calendarInteractionsQuery = (api: Api, range: { occurred_after: string; occurred_before: string }) =>
  queryOptions({
    queryKey: ['interactions', 'calendar', range],
    queryFn: async () => {
      const limit = 200
      const items: InteractionRead[] = []
      for (;;) {
        const page = await unwrap(api.GET('/interactions/', { params: { query: { ...range, skip: items.length, limit } } }))
        items.push(...page.items)
        if (page.items.length === 0 || items.length >= page.total) return { ...page, items }
      }
    },
    placeholderData: keepPreviousData,
  })

export const createInteraction = (api: Api, body: InteractionCreate) => unwrap(api.POST('/interactions/', { body }))

// The link lists are sent whole: they replace what is stored.
// `version` makes the save conditional — see useEditVersion (#142).
export const updateInteraction = (api: Api, id: string, body: InteractionCreate, version?: number) =>
  unwrap(api.PATCH('/interactions/{interaction_id}', { params: { path: { interaction_id: id } }, body: { ...body, version } }))

export const deleteInteraction = (api: Api, id: string) =>
  unwrap(api.DELETE('/interactions/{interaction_id}', { params: { path: { interaction_id: id } } }))

export const archiveInteraction = (api: Api, id: string) =>
  unwrap(api.POST('/interactions/{interaction_id}/archive', { params: { path: { interaction_id: id } } }))

export const restoreInteraction = (api: Api, id: string) =>
  unwrap(api.POST('/interactions/{interaction_id}/restore', { params: { path: { interaction_id: id } } }))

// Every list and every record tab lives under ['interactions'], so one
// invalidation reaches them all — the Flutter app refreshed only the main
// list and left the record pages' sections stale. The briefing lists today's
// and overdue ones.
export const invalidateInteractions = (queryClient: QueryClient) =>
  Promise.all([
    queryClient.invalidateQueries({ queryKey: ['interactions'] }),
    // A sent letter or mail moves a lead to contacted and is its last activity.
    queryClient.invalidateQueries({ queryKey: ['leads'] }),
    queryClient.invalidateQueries({ queryKey: ['briefing'] }),
    queryClient.invalidateQueries({ queryKey: ['contacts', 'timeline'] }),
    invalidateTags(queryClient),
    // A conversation takes the contact off the keep-in-touch list (#551).
    queryClient.invalidateQueries({ queryKey: ['keep-in-touch'] }),
  ])

// Happened / not happened, from any list.
export function useToggleHappened(api: Api, scope?: string) {
  const queryClient = useQueryClient()
  const mutationKey = useToggleKey('interaction', scope)
  const pendingId = usePendingId(mutationKey)
  const mutation = useMutation({
    mutationKey,
    mutationFn: (i: InteractionRead) =>
      unwrap(
        api.PATCH('/interactions/{interaction_id}', {
          params: { path: { interaction_id: i.id } },
          body: { done: !i.done },
        }),
      ),
    // Marking a letter or email sent moves its draft deals to lead.
    onSuccess: () => Promise.all([invalidateInteractions(queryClient), invalidateDeals(queryClient)]),
  })
  return { toggle: mutation.mutate, pendingId, error: mutation.error }
}
