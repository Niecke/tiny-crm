import { keepPreviousData, type QueryClient, queryOptions } from '@tanstack/react-query'
import { type Api, unwrap } from './api/client'
import type { LeadOrganizationMatch, LeadPromote, LeadRead } from './api/types'
import { PAGE_SIZE } from './contacts'
import { invalidateDeals } from './deals'

// Lead candidates (#534): companies found by research, not yet a relationship.
// Promoting one makes an organization and a draft deal.
type Verdict = NonNullable<LeadRead['verdict']>
type Category = NonNullable<LeadRead['category']>
type Status = LeadRead['status']
type Tone = 'success' | 'warning' | 'accent' | 'danger' | undefined

export const verdictOptions: { value: Verdict; label: string }[] = [
  { value: 'hot', label: 'Hot' },
  { value: 'warm', label: 'Warm' },
  { value: 'watch', label: 'Watch' },
  { value: 'not_a_fit', label: 'Not a fit' },
]

export const categoryOptions: { value: Category; label: string }[] = [
  { value: 'client', label: 'Client' },
  { value: 'partner', label: 'Partner' },
]

export const statusOptions: { value: Status; label: string }[] = [
  { value: 'checked', label: 'Checked' },
  { value: 'contacted', label: 'Contacted' },
  { value: 'dnc', label: 'Do not contact' },
]

// "9+" … "5+": a minimum, because a score is read as "at least this good".
export const scoreOptions = [9, 8, 7, 6, 5].map((n) => ({
  value: String(n),
  label: `${n}+`,
}))

// A stored domain may carry a scheme, www and a path; show the bare host.
export const displayDomain = (d: string) =>
  d
    .replace(/^https?:\/\//i, '')
    .replace(/^www\./i, '')
    .replace(/\/.*$/, '')

export const verdictLabel = (v: string) => verdictOptions.find((o) => o.value === v)?.label ?? v
export const categoryLabel = (c: string) => categoryOptions.find((o) => o.value === c)?.label ?? c
export const statusLabel = (s: string) => statusOptions.find((o) => o.value === s)?.label ?? s

export const verdictTone = (v: string | null | undefined): Tone =>
  v === 'hot' ? 'danger' : v === 'warm' ? 'warning' : v === 'watch' ? 'accent' : undefined
export const statusTone = (s: string): Tone => (s === 'dnc' ? 'danger' : s === 'contacted' ? 'accent' : undefined)

export type LeadFilters = {
  q?: string
  score?: number
  verdict?: Verdict
  city?: string
  industry?: string
  status?: Status
  page?: number
}

// Best score first is the server's order; the filters map one to one.
export const leadsQuery = (api: Api, { q, score, verdict, city, industry, status, page = 1 }: LeadFilters) =>
  queryOptions({
    queryKey: ['leads', 'list', { q, score, verdict, city, industry, status, page }],
    queryFn: () =>
      unwrap(
        api.GET('/leads/', {
          params: {
            query: {
              search: q || undefined,
              min_score: score,
              verdict,
              city: city || undefined,
              industry: industry || undefined,
              status,
              skip: (page - 1) * PAGE_SIZE,
              limit: PAGE_SIZE,
            },
          },
        }),
      ),
    placeholderData: keepPreviousData,
  })

export const leadQuery = (api: Api, id: string) =>
  queryOptions({
    queryKey: ['leads', 'detail', id],
    queryFn: () => unwrap(api.GET('/leads/{lead_id}', { params: { path: { lead_id: id } } })),
  })

// Organizations that look like the same company. Informs, never blocks.
export const leadMatchesQuery = (api: Api, id: string) =>
  queryOptions({
    queryKey: ['leads', 'matches', id],
    queryFn: () =>
      unwrap(
        api.GET('/leads/{lead_id}/organization-matches', {
          params: { path: { lead_id: id } },
        }),
      ),
  })

export const promoteLead = (api: Api, id: string, body: LeadPromote) =>
  unwrap(
    api.POST('/leads/{lead_id}/promote', {
      params: { path: { lead_id: id } },
      body,
    }),
  )

// Link to an organization that already exists: no organization, no deal.
export const linkLead = (api: Api, id: string, organizationId: string) =>
  unwrap(
    api.POST('/leads/{lead_id}/link', {
      params: { path: { lead_id: id } },
      body: { organization_id: organizationId },
    }),
  )

const reasonLabels: Record<LeadOrganizationMatch['matched_by'][number], string> = {
  firmenbuch: 'Firmenbuch number',
  name: 'name',
  domain: 'domain',
}

// "same name, domain": why an organization is offered for a lead.
export const matchedByLabel = (m: Pick<LeadOrganizationMatch, 'matched_by'>) =>
  `same ${m.matched_by.map((r) => reasonLabels[r]).join(', ')}`

// A promote or a link marks the lead; a promote also makes an organization and a deal, and marks the lead.
export const invalidateAfterPromote = (queryClient: QueryClient) =>
  Promise.all([
    queryClient.invalidateQueries({ queryKey: ['leads'] }),
    queryClient.invalidateQueries({ queryKey: ['organizations'] }),
    invalidateDeals(queryClient),
  ])
