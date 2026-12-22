import { queryOptions } from '@tanstack/react-query'
import { type Api, unwrap } from './api/client'
import type { components } from './api/schema'

// Handing a document over to Paperless-ngx (backend/app/jobs/paperless.py).
export type PaperlessHandover = components['schemas']['PaperlessHandoverRead']

// Queued for the worker or being worked on: the page asks again until it ends.
export const isSending = (handover: PaperlessHandover | null | undefined) =>
  !!handover && ['queued', 'uploading', 'processing'].includes(handover.status)

export const SENDING_POLL_MS = 3000

export const paperlessStatusQuery = (api: Api) =>
  queryOptions({
    queryKey: ['paperless', 'status'],
    queryFn: () => unwrap(api.GET('/paperless/status')),
  })

export const sendToPaperless = (api: Api, id: string) =>
  unwrap(api.POST('/documents/{document_id}/paperless', { params: { path: { document_id: id } } }))
