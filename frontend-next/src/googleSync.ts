import { type QueryClient, queryOptions, skipToken } from '@tanstack/react-query'
import { type Api, ApiError, unwrap } from './api/client'
import type { components } from './api/schema'
import { invalidateContacts } from './contacts'
import { invalidateDeals } from './deals'
import { invalidateInteractions } from './interactions'
import { invalidateTasks } from './tasks'

// The Google connection: two-way sync with Google Contacts
// (backend/app/google_sync.py), Gmail reading and sending.
export type SyncReport = components['schemas']['SyncReport']

// What the sync tags a CRM contact with when its Google contact is deleted or
// loses the label. Shown as a warning, because it asks for a decision: delete
// the contact here too, or clear the tag to put it back in Google.
export const GOOGLE_DELETED_TAG = 'google-deleted'

export function tagTone(tag: string): 'warning' | undefined {
  return tag === GOOGLE_DELETED_TAG ? 'warning' : undefined
}

export const googleStatusQuery = (api: Api) =>
  queryOptions({
    queryKey: ['google', 'status'],
    queryFn: () => unwrap(api.GET('/google/status')),
  })

// What Google is asked to allow on top of the contacts: reading Gmail, or
// sending through it.
export type MailPermission = 'read' | 'send'

export const googleConnectUrl = async (api: Api, permission?: MailPermission) => {
  const query = { mail: permission === 'read', send: permission === 'send' }
  return (await unwrap(api.GET('/google/connect', { params: { query } }))).authorization_url
}

// Stops mail reading (backend/app/gmail_sync.py). Filed mails stay.
export const turnOffMail = (api: Api) => unwrap(api.DELETE('/google/mail'))

// Makes the server refuse to send (backend/app/mail_sending.py).
export const turnOffSending = (api: Api) => unwrap(api.DELETE('/google/sending'))

// Sends a mail from the connected address and files it on the contact.
export async function sendContactMail(api: Api, contactId: string, body: components['schemas']['ContactMailCreate']) {
  try {
    return await unwrap(api.POST('/contacts/{contact_id}/mail', { params: { path: { contact_id: contactId } }, body }))
  } catch (error) {
    if (error instanceof ApiError) throw error
    // No answer at all: the mail may be on its way.
    throw new Error('No answer from tinyCRM. Check the Sent folder in Gmail before sending it again.', { cause: error })
  }
}

// A send that failed after its dialog was closed or left, for the app-wide
// notice (components/MailFailureNotice.tsx). Only ever set by hand.
export type MailFailure = { contactId: string; contactName: string; subject: string; message: string }

export const mailFailureQuery = queryOptions<MailFailure | null>({
  queryKey: ['mailFailure'],
  queryFn: skipToken,
  gcTime: Infinity,
})

// A sent mail is an interaction: it can move a deal, file a follow-up and
// counts as the last contact.
export const invalidateAfterMail = (queryClient: QueryClient) =>
  Promise.all([
    invalidateInteractions(queryClient),
    invalidateContacts(queryClient),
    invalidateDeals(queryClient),
    invalidateTasks(queryClient),
    queryClient.invalidateQueries({ queryKey: ['metrics'] }),
  ])

export const disconnectGoogle = (api: Api) => unwrap(api.DELETE('/google/connection'))

export const runGoogleSync = (api: Api, dryRun: boolean) =>
  unwrap(api.POST('/google/sync', { params: { query: { dry_run: dryRun } } }))

export const confirmGoogleMatching = (api: Api) => unwrap(api.POST('/google/sync/confirm'))

// The account page is where Google's consent screen sends the browser back to,
// with ?google=connected, ?google=mail_denied, ?google=send_denied,
// ?google=other_account or ?google=error.
export function connectOutcome(google: string | undefined): { tone: 'success' | 'danger'; text: string } | null {
  if (google === 'connected') return { tone: 'success', text: 'Google is connected.' }
  if (google === 'mail_denied')
    return {
      tone: 'danger',
      text: 'Google is connected, but mail reading stays off: access to Gmail was not allowed. Turn it on again and tick the Gmail box.',
    }
  if (google === 'send_denied')
    return {
      tone: 'danger',
      text: 'Google is connected, but sending mail stays off: sending through Gmail was not allowed. Turn it on again and tick the Gmail box.',
    }
  if (google === 'other_account')
    return {
      tone: 'danger',
      text: 'Nothing changed: you chose a different Google account. To read or send mail, choose the connected one. To switch accounts, disconnect Google first.',
    }
  if (google === 'error') return { tone: 'danger', text: 'Google was not connected. Nothing was stored — try again.' }
  return null
}

export type ReportSection = { title: string; items: string[] }

const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`

// A dry run's (or a sync's) report as the card lists it: the contacts it
// names, section by section, empty sections left out.
export function reportSections(report: SyncReport): ReportSection[] {
  const google = (g: { name?: string | null; resource_name: string }) => g.name || g.resource_name
  const sections: ReportSection[] = [
    {
      title: 'Matched',
      items: report.matches.map((m) => `${m.contact.name} ↔ ${google(m.google)} (by ${m.matched_on})`),
    },
    {
      title: 'Ambiguous — left alone until the duplicates are cleaned up',
      items: report.ambiguous.map((a) => `${a.contact.name} ↔ ${a.candidates.map(google).join(', ')}`),
    },
    { title: 'New in Google', items: report.create_in_google.map((c) => c.name) },
    { title: 'New in tinyCRM', items: report.create_in_crm.map(google) },
  ]
  return sections.filter((s) => s.items.length > 0)
}

// The counts that have no list of their own, as one line.
export function reportCounts(report: SyncReport): string {
  const parts = [
    report.updated_in_google && plural(report.updated_in_google, 'update to Google', 'updates to Google'),
    report.updated_in_crm && plural(report.updated_in_crm, 'update to tinyCRM', 'updates to tinyCRM'),
    report.unlinked && `${plural(report.unlinked, 'contact', 'contacts')} tagged ${GOOGLE_DELETED_TAG}`,
    report.deleted_in_google && plural(report.deleted_in_google, 'delete in Google', 'deletes in Google'),
    report.conflicts && plural(report.conflicts, 'conflict', 'conflicts'),
  ].filter(Boolean)
  return parts.length > 0 ? parts.join(' · ') : 'Nothing else to change.'
}
