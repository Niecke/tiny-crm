import { keepPreviousData, queryOptions } from '@tanstack/react-query'
import { type Api, unwrap } from './api/client'
import type { LeadBlockCreate, LeadBlockReason } from './api/types'
import { PAGE_SIZE } from './contacts'

// The block list (backend/app/leads.py): companies that must not become lead
// candidates again. Recording one erases the company's lead data at once.
export const reasonOptions: { value: LeadBlockReason; label: string }[] = [
  { value: 'objection', label: 'Objection' },
  { value: 'deleted', label: 'Deletion requested' },
  { value: 'other', label: 'Other' },
]

export const reasonLabel = (reason: string) => reasonOptions.find((o) => o.value === reason)?.label ?? reason

// Newest page first as the API orders it: by company name.
export const leadBlocksQuery = (api: Api, page = 1) =>
  queryOptions({
    queryKey: ['lead-blocks', 'list', page],
    queryFn: () =>
      unwrap(api.GET('/leads/blocks', { params: { query: { skip: (page - 1) * PAGE_SIZE, limit: PAGE_SIZE } } })),
    placeholderData: keepPreviousData,
  })

// Erases the company's candidates in the same request.
export const createLeadBlock = (api: Api, body: LeadBlockCreate) => unwrap(api.POST('/leads/blocks', { body }))

export const deleteLeadBlock = (api: Api, id: string) =>
  unwrap(api.DELETE('/leads/blocks/{block_id}', { params: { path: { block_id: id } } }))
