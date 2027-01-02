import { keepPreviousData, type QueryClient, queryOptions } from '@tanstack/react-query'
import { type Api, unwrap } from './api/client'
import type {
  DealCreate,
  DealImportSummary,
  DealRead,
  DealUpdate,
  StageProbabilityRead,
  StageProbabilityUpdate,
} from './api/types'
import { PAGE_SIZE, PICKER_LIMIT } from './contacts'
import { formatDateTime } from './format'

export type Stage = DealRead['stage']
type Status = 'open' | 'active' | 'won' | 'finished'

// The pipeline, left to right. Won starts the work rather than ending the
// deal, so a running engagement has somewhere to sit. Draft comes before
// anything is sent: the research and the letter, moved to Lead once it is out.
export const stageOptions: { value: Stage; label: string }[] = [
  { value: 'draft', label: 'Draft' },
  { value: 'lead', label: 'Lead' },
  { value: 'qualified', label: 'Qualified' },
  { value: 'proposal', label: 'Proposal' },
  { value: 'negotiation', label: 'Negotiation' },
  { value: 'won', label: 'Won' },
  { value: 'running', label: 'Running' },
  { value: 'completed', label: 'Completed' },
  { value: 'lost', label: 'Lost' },
]

// Why a deal was lost, as the closed set the API accepts (#118). Next to the
// free-text reason, not instead of it: the category is what gets counted.
export type LostCategory = NonNullable<DealRead['lost_category']>
export const lostCategoryOptions: { value: LostCategory; label: string }[] = [
  { value: 'price', label: 'Price' },
  { value: 'timing', label: 'Timing' },
  { value: 'scope', label: 'Scope' },
  { value: 'competitor', label: 'Competitor' },
  { value: 'no_response', label: 'No response' },
  { value: 'other', label: 'Other' },
]

export const stageLabel = (stage: string) => stageOptions.find((o) => o.value === stage)?.label ?? stage

// Groupings from models/deal.py. A draft is open but not in play: the numbers
// and the attention lists start at lead.
export const IN_PLAY: Stage[] = ['lead', 'qualified', 'proposal', 'negotiation']
const OPEN: Stage[] = ['draft', ...IN_PLAY]
const WON: Stage[] = ['won', 'running', 'completed']
const DECIDED: Stage[] = [...WON, 'lost']
export const isDecided = (stage: string) => DECIDED.includes(stage as Stage)
// Won, whether or not the work has started or finished since.
export const isWonSide = (stage: string) => WON.includes(stage as Stage)

// Won, or the work under way, and still in use: the moment to open the
// project the deal pays for (#119). A completed deal's work is done.
export const canStartProject = (d: Pick<DealRead, 'stage' | 'archived_at'>) =>
  (d.stage === 'won' || d.stage === 'running') && !d.archived_at

// A draft stays plain: nothing has gone out yet.
export const stageTone = (stage: string): 'success' | 'danger' | 'accent' | undefined =>
  stage === 'draft' ? undefined : stage === 'lost' ? 'danger' : WON.includes(stage as Stage) ? 'success' : 'accent'

// What the list is asked for, as the Flutter app's scope menu offers it: four
// status questions and one per stage. "On my plate" is the default — it keeps
// won and running work in view, which is what the running stage exists for.
type Scope = {
  value: string
  label: string
  status?: Status
  stage?: Stage
  // The deals in play that need looking at: no next step, or past their
  // expected close date. What the Numbers page's counts link to.
  stalled?: true
  overdue?: true
  // Lost deals whose revisit date has come.
  revisit?: true
  columns: Stage[]
}

export const scopeOptions: Scope[] = [
  {
    value: 'plate',
    label: 'On my plate',
    status: 'active',
    columns: [...OPEN, 'won', 'running'],
  },
  {
    value: 'competing',
    label: 'Still competing',
    status: 'open',
    columns: OPEN,
  },
  { value: 'won', label: 'Won (any state)', status: 'won', columns: WON },
  {
    value: 'finished',
    label: 'Finished',
    status: 'finished',
    columns: ['completed', 'lost'],
  },
  { value: 'stalled', label: 'No next step', stalled: true, columns: IN_PLAY },
  {
    value: 'overdue',
    label: 'Past expected close',
    overdue: true,
    columns: IN_PLAY,
  },
  { value: 'revisit', label: 'Due for a revisit', revisit: true, columns: ['lost'] },
  {
    value: 'all',
    label: 'All deals',
    columns: stageOptions.map((o) => o.value),
  },
  ...stageOptions.map((o) => ({
    value: `stage-${o.value}`,
    label: `· ${o.label}`,
    stage: o.value,
    columns: [o.value],
  })),
]

export const scopeOf = (value: string | undefined) => scopeOptions.find((o) => o.value === value) ?? scopeOptions[0]

export const valueTypeOptions = [
  { value: 'fixed', label: 'Fixed price' },
  { value: 'rate_based', label: 'By rate' },
  { value: 'retainer', label: 'Retainer' },
] as const

export const unitOptions = [
  { value: 'hour', label: 'hour', plural: 'hours' },
  { value: 'day', label: 'day', plural: 'days' },
  { value: 'week', label: 'week', plural: 'weeks' },
  { value: 'month', label: 'month', plural: 'months' },
] as const

// --- Public tenders (#129) ---------------------------------------------------
// A tender is a deal with a deadline and a bid/no-bid verdict; the deal's
// organization is its contracting authority.

export type DealKind = DealRead['deal_kind']

export const kindOptions: { value: DealKind; label: string }[] = [
  { value: 'direct', label: 'Direct' },
  { value: 'tender', label: 'Tender' },
]

export const cpvTypeOptions: { value: NonNullable<DealRead['cpv_type']>; label: string }[] = [
  { value: 'service', label: 'Service' },
  { value: 'supply', label: 'Supply' },
  { value: 'labour_leasing', label: 'Labour leasing' },
]

export const procedureOptions: { value: NonNullable<DealRead['procedure']>; label: string }[] = [
  { value: 'open', label: 'Open' },
  { value: 'restricted', label: 'Restricted' },
  { value: 'negotiated', label: 'Negotiated' },
  { value: 'direct_award', label: 'Direct award' },
  { value: 'competitive_dialogue', label: 'Competitive dialogue' },
  { value: 'framework_call_off', label: 'Framework call-off' },
  { value: 'other', label: 'Other' },
]

export const fitOptions: { value: NonNullable<DealRead['fit']>; label: string }[] = [
  { value: 'solo', label: 'Bid solo' },
  { value: 'consortium_only', label: 'Consortium only' },
  { value: 'no', label: 'No bid' },
]

// The label for a tender value, or null when it is not set.
export const optionLabel = (options: { value: string; label: string }[], value: string | null | undefined) =>
  value == null ? null : (options.find((o) => o.value === value)?.label ?? value)

// A yes/no that may not be known yet: null is "unknown", not "no".
export const triStateOptions = [
  { value: 'yes', label: 'Yes' },
  { value: 'no', label: 'No' },
] as const
export type TriState = '' | (typeof triStateOptions)[number]['value']
export const toTriState = (v: boolean | null | undefined): TriState => (v == null ? '' : v ? 'yes' : 'no')
export const fromTriState = (v: TriState): boolean | null => (v === '' ? null : v === 'yes')
export const triStateLabel = (v: boolean | null | undefined) => (v == null ? 'Unknown' : v ? 'Yes' : 'No')

// Whole calendar days from today to the day `iso` falls on, in the browser's
// timezone; negative once it has passed. The briefing counts the same way.
export function daysUntil(iso: string, now: Date = new Date()): number {
  const then = new Date(iso)
  const startOfDay = (d: Date) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime()
  return Math.round((startOfDay(then) - startOfDay(now)) / 86_400_000)
}

// "today", "in 3 days", "closed 2 days ago": how far off a submission deadline is.
export function deadlineDistance(iso: string, now: Date = new Date()): string {
  const days = daysUntil(iso, now)
  if (days === 0) return Date.parse(iso) < now.getTime() ? 'closed today' : 'today'
  if (days > 0) return days === 1 ? 'tomorrow' : `in ${days} days`
  return days === -1 ? 'closed yesterday' : `closed ${-days} days ago`
}

// A short tender marker for a card or a row: "Tender · due 15 Dec 2026, 10:00",
// in the warning tone for the last three days. Null on a direct deal.
export function tenderChip(
  d: Pick<DealRead, 'deal_kind' | 'submission_deadline'>,
  now: Date = new Date(),
): { label: string; tone?: 'warning' } | null {
  if (d.deal_kind !== 'tender') return null
  if (!d.submission_deadline) return { label: 'Tender' }
  const days = daysUntil(d.submission_deadline, now)
  return {
    label: `Tender · due ${formatDateTime(d.submission_deadline)}`,
    tone: days >= 0 && days <= 3 ? 'warning' : undefined,
  }
}

// Money comes as the exact decimal string the API sent and is never turned
// into a float: grouped thousands and two decimals. What cannot be parsed is
// shown as it came.
export function formatAmount(amount: string): string {
  const match = /^(-?)(\d+)(?:\.(\d*))?$/.exec(amount.trim())
  if (!match) return amount
  const [, sign, whole, fraction = ''] = match
  return `${sign}${whole.replace(/\B(?=(\d{3})+(?!\d))/g, ',')}.${fraction.padEnd(2, '0')}`
}

// The amount with the currency code after.
export const formatMoney = (amount: string, currency: string): string => `${formatAmount(amount)} ${currency}`

// What a deal is worth, in the shape it is priced in: the total when one can
// be derived, else the rate. An open-ended engagement shows its rate and says
// so, rather than reading as unpriced.
export function dealValue(d: DealRead): {
  headline: string | null
  detail: string | null
} {
  const unit = unitOptions.find((u) => u.value === d.rate_unit)
  const volumeUnit = unitOptions.find((u) => u.value === d.volume_unit)
  const total = d.expected_value ? formatMoney(d.expected_value, d.currency) : null
  const rate = d.rate && unit ? `${formatMoney(d.rate, d.currency)}/${unit.label}` : null
  let detail: string | null = null
  if (d.is_open_ended) detail = 'Open-ended — no total to forecast'
  else if (total && rate && d.estimated_volume) detail = `${rate} × ${d.estimated_volume} ${volumeUnit?.plural ?? ''}`.trim()
  else if (!total && d.estimated_volume && unit && volumeUnit)
    detail = `Estimated in ${volumeUnit.plural} at a ${unit.label} rate — no total derived`
  return { headline: total ?? rate, detail }
}

// A short form for a card or a row.
export function valueSummary(d: DealRead): string | null {
  const { headline } = dealValue(d)
  return d.is_open_ended && headline ? `${headline} · open-ended` : headline
}

// The probability a weighted figure uses for this deal (#120): the typed one,
// else its stage's default, marked as such so the two are never confused.
// Null where there is neither — a draft, or an old decided deal.
export function probabilityFact(d: DealRead): { value: string; stageDefault: boolean } | null {
  if (d.effective_probability == null) return null
  return { value: `${d.effective_probability}%`, stageDefault: d.probability_source === 'stage_default' }
}

export type DealFilters = { q?: string; scope?: string; kind?: DealKind; archived?: boolean; page?: number }
// The deal pages' search params: the filters of the list, and which view of it.
export type DealSearch = DealFilters & { view?: 'list' }

const scopeQuery = (scope: string | undefined) => {
  const s = scopeOf(scope)
  return {
    status: s.status,
    stage: s.stage,
    stalled: s.stalled,
    overdue: s.overdue,
    revisit: s.revisit,
  }
}

// Soonest expected close first — the API's order.
export const dealsQuery = (api: Api, { q, scope, kind, archived, page = 1 }: DealFilters) =>
  queryOptions({
    queryKey: ['deals', 'list', { q, scope, kind, archived, page }],
    queryFn: () =>
      unwrap(
        api.GET('/deals/', {
          params: {
            query: {
              search: q || undefined,
              // The archive is read whole: a scope is a question about the pipeline.
              ...(archived ? { archived: true } : scopeQuery(scope)),
              kind,
              skip: (page - 1) * PAGE_SIZE,
              limit: PAGE_SIZE,
            },
          },
        }),
      ),
    placeholderData: keepPreviousData,
  })

// The board shows every deal in scope at once, grouped by stage in the page.
// 200 is the API's page cap; past that the board says what it is not showing.
export const BOARD_LIMIT = 200

export const boardQuery = (api: Api, { q, scope, kind }: DealFilters) =>
  queryOptions({
    queryKey: ['deals', 'board', { q, scope, kind }],
    queryFn: () =>
      unwrap(
        api.GET('/deals/', {
          params: {
            query: {
              search: q || undefined,
              ...scopeQuery(scope),
              kind,
              limit: BOARD_LIMIT,
            },
          },
        }),
      ),
    placeholderData: keepPreviousData,
  })

export const dealQuery = (api: Api, id: string) =>
  queryOptions({
    queryKey: ['deals', 'detail', id],
    queryFn: () => unwrap(api.GET('/deals/{deal_id}', { params: { path: { deal_id: id } } })),
  })

export const linkedDealsQuery = (api: Api, link: { contact_id?: string; organization_id?: string }, page = 1) =>
  queryOptions({
    queryKey: ['deals', 'linked', link, page],
    queryFn: () =>
      unwrap(
        api.GET('/deals/', {
          params: {
            query: { ...link, skip: (page - 1) * PAGE_SIZE, limit: PAGE_SIZE },
          },
        }),
      ),
  })

// Suggestions for a deal picker, by title. Ten is plenty for a dropdown.
export const dealOptionsQuery = (api: Api, search: string) =>
  queryOptions({
    queryKey: ['deals', 'options', search],
    queryFn: () =>
      unwrap(
        api.GET('/deals/', {
          params: {
            query: { search: search || undefined, limit: PICKER_LIMIT },
          },
        }),
      ),
    placeholderData: keepPreviousData,
  })

export const createDeal = (api: Api, body: DealCreate) => unwrap(api.POST('/deals/', { body }))

// `version` makes the save conditional — see useEditVersion (#142).
export const updateDeal = (api: Api, id: string, body: DealUpdate, version?: number) =>
  unwrap(
    api.PATCH('/deals/{deal_id}', {
      params: { path: { deal_id: id } },
      body: { ...body, version },
    }),
  )

export const deleteDeal = (api: Api, id: string) => unwrap(api.DELETE('/deals/{deal_id}', { params: { path: { deal_id: id } } }))

export const archiveDeal = (api: Api, id: string) =>
  unwrap(api.POST('/deals/{deal_id}/archive', { params: { path: { deal_id: id } } }))

export const restoreDeal = (api: Api, id: string) =>
  unwrap(api.POST('/deals/{deal_id}/restore', { params: { path: { deal_id: id } } }))

// The one move the pipeline is made of. The server stamps or clears the close
// date, pins probability to 100 or 0 once decided, and keeps a lost reason
// only on a lost deal.
// What a loss is filed with. Everything optional: a kanban drag is never held
// up by a dialog.
export type LostDetails = {
  reason?: string | null
  category?: LostCategory | null
  revisitAt?: string | null
}

// The lost fields go only with a move to Lost; the API refuses them otherwise.
// `completeTaskIds` are open tasks of the deal to complete along with a move to
// Won or Lost (#696), sent only when there are some.
export const moveDeal = (api: Api, id: string, stage: Stage, lost: LostDetails = {}, completeTaskIds: string[] = []) =>
  unwrap(
    api.POST('/deals/{deal_id}/stage', {
      params: { path: { deal_id: id } },
      body: {
        ...(stage === 'lost'
          ? {
              stage,
              lost_reason: lost.reason || null,
              lost_category: lost.category || null,
              revisit_at: lost.revisitAt || null,
            }
          : { stage, lost_reason: null }),
        ...(completeTaskIds.length > 0 && { complete_task_ids: completeTaskIds }),
      },
    }),
  )

export async function importDeals(api: Api, file: File, format = 'lead_generation'): Promise<DealImportSummary> {
  const form = new FormData()
  form.append('file', file)
  return unwrap(
    api.POST('/deals/import', {
      params: { query: { format } },
      body: {} as never,
      bodySerializer: () => form,
    }),
  )
}

// Deal titles also show on tasks and in the briefing.
export const invalidateDeals = (queryClient: QueryClient) =>
  Promise.all([
    queryClient.invalidateQueries({ queryKey: ['deals'] }),
    // A lead shows the open deal of its organization.
    queryClient.invalidateQueries({ queryKey: ['leads'] }),
    queryClient.invalidateQueries({ queryKey: ['briefing'] }),
    queryClient.invalidateQueries({ queryKey: ['tasks'] }),
    queryClient.invalidateQueries({ queryKey: ['contacts', 'timeline'] }),
    // A lost deal's revisit date is a reason on the keep-in-touch list (#551).
    queryClient.invalidateQueries({ queryKey: ['keep-in-touch'] }),
  ])

// The operator's default probability per stage in play (#120).
export const stageProbabilitiesQuery = (api: Api) =>
  queryOptions({
    queryKey: ['deals', 'stage-probabilities'],
    queryFn: () => unwrap(api.GET('/deals/stage-probabilities')),
  })

export const saveStageProbabilities = (api: Api, body: StageProbabilityUpdate[]) =>
  unwrap(api.PUT('/deals/stage-probabilities', { body }))

// The form's values, one string per stage, as the PUT body. Every stage is
// sent; the server stores only those that differ from the repo's value.
export const stageProbabilityBody = (values: Record<string, string>): StageProbabilityUpdate[] =>
  IN_PLAY.map((stage) => ({ stage: stage as StageProbabilityUpdate['stage'], probability: Number(values[stage]) }))

export const stageProbabilityValues = (rows: StageProbabilityRead[]): Record<string, string> =>
  Object.fromEntries(rows.map((r) => [r.stage, String(r.probability)]))

// An organization's Deals tab (#691): its own deals and those of its people that
// name no organization, open ones first.
export const organizationDealsQuery = (api: Api, organizationId: string, page = 1) =>
  queryOptions({
    queryKey: ['deals', 'by-organization', organizationId, page],
    queryFn: () =>
      unwrap(
        api.GET('/deals/', {
          params: {
            query: {
              organization_id: organizationId,
              include_contacts: true,
              sort: 'open_first',
              skip: (page - 1) * PAGE_SIZE,
              limit: PAGE_SIZE,
            },
          },
        }),
      ),
    placeholderData: keepPreviousData,
  })
