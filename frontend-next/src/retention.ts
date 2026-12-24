import { keepPreviousData, queryOptions, useMutation, useQueryClient } from '@tanstack/react-query'
import { type Api, unwrap } from './api/client'
import type { RecordRetention, RetentionEntry, RetentionReason } from './api/types'
import { PAGE_SIZE } from './contacts'
import { formatDay } from './format'

// Outreach data due for deletion (backend/app/retention.py): the nightly job
// marks it, and nothing is deleted until it is approved here.

// How often the list is asked again while an approved entry is being erased.
export const DELETING_POLL_MS = 3000

export const isDeleting = (entry: RetentionEntry) => entry.approved_at !== null && entry.error === null

export const retentionQuery = (api: Api, page: number) =>
  queryOptions({
    queryKey: ['retention', 'list', page],
    queryFn: () =>
      unwrap(api.GET('/retention/', { params: { query: { skip: (page - 1) * PAGE_SIZE, limit: PAGE_SIZE } } })),
    placeholderData: keepPreviousData,
    refetchInterval: (query) => (query.state.data?.items.some(isDeleting) ? DELETING_POLL_MS : false),
  })

// The nav badge, and the number "Delete all" approves.
export const retentionCountQuery = (api: Api) =>
  queryOptions({
    queryKey: ['retention', 'count'],
    queryFn: () => unwrap(api.GET('/retention/count')),
  })

export function useRetentionActions(api: Api) {
  const queryClient = useQueryClient()
  // Also after a refusal: a 409 means the list on screen is out of date.
  const refresh = () => queryClient.invalidateQueries({ queryKey: ['retention'] })
  const approve = useMutation({
    mutationFn: (id: string) =>
      unwrap(api.POST('/retention/{mark_id}/approve', { params: { path: { mark_id: id } } })),
    onSettled: refresh,
  })
  const approveAll = useMutation({
    mutationFn: (expected: number) => unwrap(api.POST('/retention/approve-all', { body: { expected } })),
    onSettled: refresh,
  })
  const keep = useMutation({
    mutationFn: (id: string) => unwrap(api.POST('/retention/{mark_id}/keep', { params: { path: { mark_id: id } } })),
    onSettled: () =>
      Promise.all([
        refresh(),
        queryClient.invalidateQueries({ queryKey: ['organizations'] }),
        queryClient.invalidateQueries({ queryKey: ['contacts'] }),
      ]),
  })
  return { approve, approveAll, keep }
}

const counted = (n: number, one: string) => (n === 0 ? null : `${n} ${n === 1 ? one : `${one}s`}`)

// "Deletes 2 contacts, 1 letter. Anonymizes 1 deal."
export function removalText({ kind, counts }: Pick<RetentionEntry, 'kind' | 'counts'>): string {
  const deleted = [
    counted(counts.contacts, 'contact'),
    counted(counts.interactions, 'interaction'),
    counted(counts.letters, 'letter'),
    counted(counts.documents, 'document'),
    counted(counts.tasks, 'task'),
    counted(counts.captures, 'capture'),
    counted(counts.lead_candidates, 'lead candidate'),
  ].filter(Boolean)
  if (deleted.length === 0 && kind === 'organization') deleted.push('the organization')
  const masked = counted(counts.deals, 'deal')
  return [deleted.length > 0 && `Deletes ${deleted.join(', ')}.`, masked && `Anonymizes ${masked}.`]
    .filter(Boolean)
    .join(' ')
}

const reasonLabels: Record<RetentionReason, string> = {
  keep_flag: 'marked as keep',
  won_deal: 'won deal',
  project: 'project',
  customer: 'customer',
  personal_network: 'personal network',
  inbound: 'they got in touch',
}

// What the record page says under "Data retention". `due` is a link there.
export function retentionText({ status, reasons, due_on }: RecordRetention): string {
  switch (status) {
    case 'scheduled':
      return `Due for deletion on ${formatDay(due_on)}, 2 years after the last contact`
    case 'due':
      return 'Due for deletion, waiting for your approval'
    case 'approved':
      return 'Being deleted'
    case 'kept':
      return `Kept: ${reasons.map((r) => reasonLabels[r]).join(', ')}`
    case 'not_outreach':
      return 'Not outreach data'
  }
}

export const recordRetentionQuery = (api: Api, kind: 'organization' | 'contact', id: string) =>
  queryOptions({
    queryKey: [`${kind}s`, 'retention', id],
    queryFn: () =>
      unwrap(
        kind === 'organization'
          ? api.GET('/organizations/{organization_id}/retention', { params: { path: { organization_id: id } } })
          : api.GET('/contacts/{contact_id}/retention', { params: { path: { contact_id: id } } }),
      ),
  })
