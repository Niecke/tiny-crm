import { keepPreviousData, type QueryClient, queryOptions } from '@tanstack/react-query'
import { type Api, unwrap } from './api/client'
import type { ProposalEntity, ProposalRead, ProposalStatus } from './api/types'
import { contactQuery } from './contacts'
import { dealQuery } from './deals'
import { interactionQuery } from './interactions'
import { leadQuery } from './leads'
import { organizationQuery } from './organizations'
import { profileQuery, statusLabel, typeLabel } from './profiles'
import { projectQuery } from './projects'
import { recurrenceOptions, taskQuery } from './tasks'

// What agents propose (backend/app/proposals.py): a create, update or archive
// that waits here until the operator approves, edits or rejects it.

// Oldest first, so a page of decided proposals ends before the newest ones;
// the inbox asks for another PROPOSALS_LIMIT at a time.
export const PROPOSALS_LIMIT = 100

export const proposalsQuery = (api: Api, status: ProposalStatus, limit = PROPOSALS_LIMIT) =>
  queryOptions({
    queryKey: ['proposals', 'list', status, limit],
    queryFn: () => unwrap(api.GET('/proposals/', { params: { query: { status, limit } } })),
    placeholderData: keepPreviousData,
  })

// The nav badge.
export const proposalCountQuery = (api: Api) =>
  queryOptions({
    queryKey: ['proposals', 'count'],
    queryFn: () => unwrap(api.GET('/proposals/count')),
  })

// What the reviewer edited, if they did: the form's whole body, and the version
// of the record they were looking at, so a change made meanwhile is a 409.
export type Approval = { payload?: Record<string, unknown>; version?: number | null }

export const approveProposal = (api: Api, id: string, body?: Approval) =>
  unwrap(api.POST('/proposals/{proposal_id}/approve', { params: { path: { proposal_id: id } }, body }))

export const rejectProposal = (api: Api, id: string, reason?: string) =>
  unwrap(
    api.POST('/proposals/{proposal_id}/reject', {
      params: { path: { proposal_id: id } },
      body: { rejection_reason: reason || null },
    }),
  )

// The record an update is about, as the edit form needs it: fetched fresh, so
// the version the reviewer approves against is the one they were looking at.
export function targetRecord(queryClient: QueryClient, api: Api, type: ProposalEntity, id: string): Promise<unknown> {
  switch (type) {
    case 'contact':
      return queryClient.fetchQuery(contactQuery(api, id))
    case 'organization':
      return queryClient.fetchQuery(organizationQuery(api, id))
    case 'deal':
      return queryClient.fetchQuery(dealQuery(api, id))
    case 'task':
      return queryClient.fetchQuery(taskQuery(api, id))
    case 'interaction':
      return queryClient.fetchQuery(interactionQuery(api, id))
    case 'lead_candidate':
      return queryClient.fetchQuery(leadQuery(api, id))
    case 'profile':
      return queryClient.fetchQuery(profileQuery(api, id))
    case 'project':
      return queryClient.fetchQuery(projectQuery(api, id))
    case 'sequence_enrollment':
      // Only ever a create: there is no record to edit.
      return Promise.resolve(null)
  }
}

const entityLabels: Record<ProposalEntity, string> = {
  contact: 'contact',
  organization: 'organization',
  deal: 'deal',
  task: 'task',
  interaction: 'interaction',
  lead_candidate: 'lead candidate',
  sequence_enrollment: 'sequence',
  profile: 'profile',
  project: 'project',
}

const fieldNames: Record<string, string> = {
  sequence_template_id: 'Sequence',
  organization_id: 'Organization',
  contact_id: 'Contact',
  deal_id: 'Deal',
  interaction_id: 'Interaction',
  contact_ids: 'Contacts',
  organization_ids: 'Organizations',
  deal_ids: 'Deals',
  project_ids: 'Projects',
  task_ids: 'Tasks',
  document_ids: 'Documents',
  start_date: 'Start',
  end_date: 'End',
  expected_close_date: 'Expected close',
  due_date: 'Due',
  occurred_at: 'When',
  duration_minutes: 'Duration (minutes)',
  collected_on: 'Collected',
  source_url: 'Source URL',
  entry_angle: 'Report',
  profile_url: 'Profile URL',
  last_reviewed_on: 'Last reviewed',
  last_contact_on: 'Last contact',
}

// On a profile the cadence is how often it is reviewed, not how a task repeats.
const profileFieldNames: Record<string, string> = {
  recurrence_rule: 'Review',
  recurrence_interval: 'Review interval',
}

// Stored values of a profile that read as the profile pages word them.
const profileValueLabels: Record<string, (value: string) => string> = {
  type: typeLabel,
  status: statusLabel,
  recurrence_rule: (value) => recurrenceOptions.find((o) => o.value === value)?.label ?? value,
}

// "job_title" -> "Job title". A few fields read better than their key does.
export function fieldLabel(entityType: ProposalEntity, key: string): string {
  const known = (entityType === 'profile' ? profileFieldNames[key] : undefined) ?? fieldNames[key]
  if (known) return known
  const words = key.replace(/_/g, ' ')
  return words.charAt(0).toUpperCase() + words.slice(1)
}

const EMPTY = '—'

// A value as a person reads it: names instead of ids, "Yes" instead of true.
export function formatValue(value: unknown, labels: Record<string, string> = {}): string {
  if (value === null || value === undefined || value === '') return EMPTY
  if (typeof value === 'boolean') return value ? 'Yes' : 'No'
  if (Array.isArray(value)) return value.length === 0 ? EMPTY : value.map((v) => formatValue(v, labels)).join(', ')
  if (typeof value === 'string') return labels[value] ?? value
  if (typeof value === 'object') return JSON.stringify(value)
  return String(value)
}

// The web page a value of a research proposal comes from.
export type FieldSource = ProposalRead['field_sources'][string]

export type DiffRow = {
  field: string
  current: string | null
  proposed: string
  changed: boolean
  source?: FieldSource
}

// "https://www.acp.at/impressum" -> "www.acp.at/impressum", cut to fit a cell.
export function shortUrl(url: string): string {
  const short = url.replace(/^https?:\/\//, '').replace(/\/$/, '')
  return short.length > 48 ? `${short.slice(0, 47)}…` : short
}

// One row per proposed field. `current` is null for a create, which has
// nothing to compare against; an update flags the rows that really differ,
// since an agent may well propose a value the record already has.
export function diffRows(proposal: ProposalRead, labels: Record<string, string> = {}): DiffRow[] {
  const proposed = proposal.applied_payload ?? proposal.proposed_payload
  const current = proposal.current
  return Object.entries(proposed).map(([key, value]) => {
    const field = fieldLabel(proposal.entity_type, key)
    const word = proposal.entity_type === 'profile' ? profileValueLabels[key] : undefined
    const show = (v: unknown) => (word && typeof v === 'string' ? word(v) : formatValue(v, labels))
    // A value the reviewer changed is not the one the page was checked for.
    const edited = JSON.stringify(proposal.proposed_payload[key]) !== JSON.stringify(value)
    const source = edited ? undefined : proposal.field_sources?.[key]
    if (proposal.action === 'create' || !current) {
      return { field, current: null, proposed: show(value), changed: true, source }
    }
    return {
      field,
      source,
      current: show(current[key]),
      proposed: show(value),
      changed: JSON.stringify(current[key] ?? null) !== JSON.stringify(value ?? null),
    }
  })
}

// "New contact", "Update deal", "Archive task".
export function actionTitle(proposal: Pick<ProposalRead, 'action' | 'entity_type'>): string {
  const verb = { create: 'New', update: 'Update', archive: 'Archive' }[proposal.action]
  return `${verb} ${entityLabels[proposal.entity_type]}`
}
