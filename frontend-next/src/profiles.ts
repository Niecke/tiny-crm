import { keepPreviousData, type QueryClient, queryOptions } from '@tanstack/react-query'
import { type Api, unwrap } from './api/client'
import type { ProfileCreate, ProfileRead, ProfileUpdate } from './api/types'
import { PAGE_SIZE } from './contacts'
import { formatMoney } from './deals'

// Profiles & listings (#110): where the operator is listed, at what rate, and
// when that was last reviewed.
type Type = ProfileRead['type']
type Status = ProfileRead['status']

export const typeOptions: { value: Type; label: string; plural: string }[] = [
  { value: 'agency', label: 'Agency / recruiter', plural: 'Agencies' },
  { value: 'job_board', label: 'Job board / project platform', plural: 'Job boards' },
  { value: 'directory', label: 'Directory', plural: 'Directories' },
  { value: 'social', label: 'Social', plural: 'Social' },
  { value: 'partner_program', label: 'Partner program', plural: 'Partner programs' },
]

export const statusOptions: { value: Status; label: string }[] = [
  { value: 'registered', label: 'Registered' },
  { value: 'cv_submitted', label: 'CV submitted' },
  { value: 'framework_contract', label: 'Framework contract' },
  { value: 'active_in_project', label: 'Active in project' },
  { value: 'paused', label: 'Paused' },
  { value: 'outdated', label: 'Outdated' },
  { value: 'deleted', label: 'Deleted on the platform' },
]

export const typeLabel = (type: string) => typeOptions.find((o) => o.value === type)?.label ?? type
export const statusLabel = (status: string) => statusOptions.find((o) => o.value === status)?.label ?? status

// "850.00 EUR", or null when the platform states no rate.
export const rateLabel = (p: Pick<ProfileRead, 'day_rate' | 'currency'>): string | null =>
  p.day_rate === null || p.day_rate === undefined ? null : formatMoney(String(p.day_rate), p.currency)

// Past its review date. `today` is the reader's own calendar day (YYYY-MM-DD),
// which the server cannot know; it compares as a string.
export const isOverdue = (p: Pick<ProfileRead, 'review_due_on'>, today: string) => p.review_due_on < today

// The reader's calendar day as YYYY-MM-DD.
export const todayIso = (now: Date = new Date()) =>
  `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`

export type ProfileSort = 'last_reviewed' | '-last_reviewed'

export type ProfileFilters = {
  q?: string
  type?: Type
  status?: Status
  sort?: ProfileSort
  archived?: boolean
  page?: number
}

// Oldest review first by default: the order a review round is worked in.
export const profilesQuery = (api: Api, { q, type, status, sort = 'last_reviewed', archived, page = 1 }: ProfileFilters) =>
  queryOptions({
    queryKey: ['profiles', 'list', { q, type, status, sort, archived, page }],
    queryFn: () =>
      unwrap(
        api.GET('/profiles/', {
          params: {
            query: {
              search: q || undefined,
              type,
              status,
              sort,
              archived: archived || undefined,
              skip: (page - 1) * PAGE_SIZE,
              limit: PAGE_SIZE,
            },
          },
        }),
      ),
    placeholderData: keepPreviousData,
  })

// The profiles on one organization or contact page.
export const linkedProfilesQuery = (api: Api, link: { organization_id?: string; contact_id?: string }) =>
  queryOptions({
    queryKey: ['profiles', 'linked', link],
    queryFn: () => unwrap(api.GET('/profiles/', { params: { query: { ...link, limit: 50 } } })),
  })

export const profileQuery = (api: Api, id: string) =>
  queryOptions({
    queryKey: ['profiles', 'detail', id],
    queryFn: () => unwrap(api.GET('/profiles/{profile_id}', { params: { path: { profile_id: id } } })),
  })

export const createProfile = (api: Api, body: ProfileCreate) => unwrap(api.POST('/profiles/', { body }))

// `version` makes the save conditional — see useEditVersion (#142).
export const updateProfile = (api: Api, id: string, body: ProfileUpdate, version?: number) =>
  unwrap(api.PATCH('/profiles/{profile_id}', { params: { path: { profile_id: id } }, body: { ...body, version } }))

export const deleteProfile = (api: Api, id: string) =>
  unwrap(api.DELETE('/profiles/{profile_id}', { params: { path: { profile_id: id } } }))

export const archiveProfile = (api: Api, id: string) =>
  unwrap(api.POST('/profiles/{profile_id}/archive', { params: { path: { profile_id: id } } }))

export const restoreProfile = (api: Api, id: string) =>
  unwrap(api.POST('/profiles/{profile_id}/restore', { params: { path: { profile_id: id } } }))

// Creating or renaming a profile creates or renames its review task.
export const invalidateProfiles = (queryClient: QueryClient) =>
  Promise.all([['profiles'], ['tasks'], ['briefing']].map((queryKey) => queryClient.invalidateQueries({ queryKey })))
