import { queryOptions } from '@tanstack/react-query'
import { type Api, unwrap } from './api/client'
import type { components } from './api/schema'

// The private address to BCC sent mail to and forward incoming mail to (backend/app/auth/mail_inbox.py).
// The status never holds the address; only the response that turns the inbox
// on or replaces the address does.
export type MailInboxStatus = components['schemas']['MailInboxStatus']
export type MailInboxCreated = components['schemas']['MailInboxCreated']

export const MAX_SENDERS = 10

export const mailInboxQuery = (api: Api) =>
  queryOptions({
    queryKey: ['mail-inbox'],
    queryFn: () => unwrap(api.GET('/users/me/mail-inbox')),
  })

// Turns the inbox on, or replaces its address: the old one stops filing.
export const createMailInbox = (api: Api) => unwrap(api.POST('/users/me/mail-inbox'))

// Replaces the whole list of other addresses the user sends from.
export const saveSenders = (api: Api, senders: string[]) =>
  unwrap(api.PATCH('/users/me/mail-inbox', { body: { senders } }))

export const deleteMailInbox = (api: Api) => unwrap(api.DELETE('/users/me/mail-inbox'))
