import { keepPreviousData, type QueryClient, queryOptions, useQuery } from '@tanstack/react-query'
import { type Api, unwrap } from './api/client'
import type { ContactCreate, ContactRead, TimelineItemType, VCardImportSummary } from './api/types'
import { saveBlob } from './download'
import { invalidateTags } from './tags'
import { useDebounced } from './useDebounced'

// Rows per page on every paged list (FRONTEND.md, "Paging").
export const PAGE_SIZE = 25

// Rows a picker's dropdown asks for. The list scrolls, so this is more than
// anyone reads through; past it the dropdown says how many it left out rather
// than looking complete (#228).
export const PICKER_LIMIT = 50

// How many matches a picker's page did not bring along.
export const notShown = (page: { total: number; items: unknown[] } | undefined) =>
  page ? Math.max(0, page.total - page.items.length) : 0

// The fixed vocabularies, in the order the Flutter app offers them. The values
// are the API's; the schema types them, so a value the backend does not have
// is a compile error.
type Lifecycle = NonNullable<ContactCreate['lifecycle_status']>
type Relation = NonNullable<ContactCreate['relation_type']>
type Source = NonNullable<ContactCreate['source']>

export const lifecycleOptions: { value: Lifecycle; label: string }[] = [
  { value: 'lead', label: 'Lead' },
  { value: 'prospect', label: 'Prospect' },
  { value: 'customer', label: 'Customer' },
  { value: 'former', label: 'Former' },
]

export const relationOptions: { value: Relation; label: string }[] = [
  { value: 'customer', label: 'Customer' },
  { value: 'partner', label: 'Partner' },
  { value: 'subcontracting_target', label: 'Subcontracting target' },
  { value: 'contracting_authority', label: 'Contracting authority' },
  { value: 'former_colleague', label: 'Former colleague' },
  { value: 'network', label: 'Network' },
]

export const sourceOptions: { value: Source; label: string }[] = [
  { value: 'referral', label: 'Referral' },
  { value: 'inbound', label: 'Inbound' },
  { value: 'outbound', label: 'Outbound' },
  { value: 'event', label: 'Event' },
  { value: 'job_board', label: 'Job board' },
  { value: 'tender_portal', label: 'Tender portal' },
  { value: 'other', label: 'Other' },
]

export const labelOf = (options: { value: string; label: string }[], value: string | null | undefined) =>
  options.find((o) => o.value === value)?.label ?? value ?? ''

// Three answers, not two: "never asked" is the one that produces the next
// approach, so it is shown rather than left blank.
export function freelancerAnswer(value: boolean | null | undefined): { label: string; tone?: 'success' | 'accent' } {
  if (value === true) return { label: 'Works with freelancers', tone: 'success' }
  if (value === false) return { label: 'Does not use freelancers' }
  return { label: 'Never asked about freelancers', tone: 'accent' }
}

// On what grounds an unsolicited email may go out (§174 TKG 2021). The values
// are the API's; contacts and organizations share the set.
type FirstContactBasis = NonNullable<ContactCreate['first_contact_basis']>

export const firstContactBasisOptions: { value: FirstContactBasis; label: string }[] = [
  { value: 'postal_or_in_person_only', label: 'Postal or in person only' },
  { value: 'public_tender', label: 'Public tender — they invited offers' },
  { value: 'consent_given', label: 'Consent given' },
  { value: 'existing_relationship', label: 'Existing relationship' },
]

// What a record starts with when nothing has been recorded: the safe
// assumption, and the server's default. For bodies built outside the forms.
export const NO_CHANNEL_BASIS = {
  first_contact_basis: 'postal_or_in_person_only',
  do_not_contact: false,
  // Not marked as keep either (data retention).
  retention_keep: false,
} as const

export type ChannelState = {
  emailAllowed: boolean
  // The chip.
  label: string
  tone: 'danger' | 'warning' | undefined
  // Why the email link is disabled; null when it is not.
  reason: string | null
}

// May I write to them? The one place the rule lives, so the list chip and every
// mailto: link agree. "Do not contact" overrides every basis; postal or in
// person only — the default, nothing recorded — allows no email; every other
// basis is the operator's recorded judgement that it may go out.
export function channelState({
  first_contact_basis,
  do_not_contact,
}: {
  first_contact_basis?: string | null
  do_not_contact?: boolean | null
}): ChannelState {
  if (do_not_contact) {
    return { emailAllowed: false, label: 'Do not contact', tone: 'danger', reason: 'Do not contact' }
  }
  switch (first_contact_basis) {
    case 'public_tender':
      return { emailAllowed: true, label: 'Tender', tone: undefined, reason: null }
    case 'consent_given':
      return { emailAllowed: true, label: 'Consent', tone: undefined, reason: null }
    case 'existing_relationship':
      return { emailAllowed: true, label: 'Existing relationship', tone: undefined, reason: null }
    default:
      return {
        emailAllowed: false,
        label: 'Postal only',
        tone: 'warning',
        reason: 'No basis for unsolicited email — postal or in person only',
      }
  }
}

export type ContactFilters = {
  q?: string
  status?: Lifecycle
  relation?: Relation
  // Only contacts carrying every one of these, picked from GET /tags (#15).
  tags?: string[]
  sort?: ContactSort
  attention?: ContactAttention
  // The archive instead of the list (#140).
  archived?: boolean
  page?: number
}

export type ContactSort = 'name' | 'last_contact'

export type ContactAttention = 'awaiting_reply' | 'untouched'

// Who needs attention, as the Numbers page counts them (#271).
export const contactAttentionOptions: { value: ContactAttention; label: string }[] = [
  { value: 'awaiting_reply', label: 'Awaiting a reply' },
  { value: 'untouched', label: 'Untouched for 90 days' },
]

export const contactSortOptions: { value: ContactSort; label: string }[] = [
  { value: 'name', label: 'Name' },
  { value: 'last_contact', label: 'Last contact' },
]

// Sorted by name on the server unless `sort` says otherwise.
export const contactsQuery = (api: Api, { q, status, relation, tags, sort, attention, archived, page = 1 }: ContactFilters) =>
  queryOptions({
    queryKey: ['contacts', 'list', { q, status, relation, tags, sort, attention, archived, page }],
    queryFn: () =>
      unwrap(
        api.GET('/contacts/', {
          params: {
            query: {
              search: q || undefined,
              lifecycle_status: status,
              relation_type: relation,
              tag: tags?.length ? tags : undefined,
              sort,
              attention,
              archived: archived || undefined,
              skip: (page - 1) * PAGE_SIZE,
              limit: PAGE_SIZE,
            },
          },
        }),
      ),
    placeholderData: keepPreviousData,
  })

export const contactQuery = (api: Api, id: string) =>
  queryOptions({
    queryKey: ['contacts', 'detail', id],
    queryFn: () => unwrap(api.GET('/contacts/{contact_id}', { params: { path: { contact_id: id } } })),
  })

export type TimelineFilters = {
  types?: TimelineItemType[]
  archived?: boolean
}

export const contactTimelineQuery = (
  api: Api,
  contactId: string,
  filter?: TimelineFilters,
  page = 1,
) =>
  queryOptions({
    queryKey: ['contacts', 'timeline', contactId, filter, page],
    queryFn: () =>
      unwrap(
        api.GET('/contacts/{contact_id}/timeline', {
          params: {
            path: { contact_id: contactId },
            query: {
              types: filter?.types,
              archived: filter?.archived ?? false,
              skip: (page - 1) * PAGE_SIZE,
              limit: PAGE_SIZE,
            },
          },
        }),
      ),
    placeholderData: keepPreviousData,
  })

// Suggestions for a contact picker, by name.
export const contactOptionsQuery = (api: Api, search: string) =>
  queryOptions({
    queryKey: ['contacts', 'options', search],
    queryFn: () => unwrap(api.GET('/contacts/', { params: { query: { search: search || undefined, limit: PICKER_LIMIT } } })),
    placeholderData: keepPreviousData,
  })

// Who may already be the person being filed: same email, or a similar name
// (#141). A warning only — nothing refuses the save.
export type DuplicateQuestion = { name?: string; email?: string; excludeId?: string }

export const findDuplicateContacts = (api: Api, { name, email, excludeId }: DuplicateQuestion) =>
  unwrap(
    api.GET('/contacts/duplicates', {
      params: { query: { name: name || undefined, email: email || undefined, exclude_id: excludeId } },
    }),
  )

// Worth asking about: two letters match half the address book, and a half-typed
// email matches nobody.
export const worthCheckingForDuplicates = (name: string, email: string) =>
  name.trim().length >= 3 || email.includes('@')

// The matches for what is being typed, asked once the typing pauses. Empty
// while there is too little to go on.
export function useDuplicateContacts(api: Api, name: string, email: string, excludeId?: string): ContactRead[] {
  const debouncedName = useDebounced(name.trim())
  const debouncedEmail = useDebounced(email.trim())
  const enabled = worthCheckingForDuplicates(debouncedName, debouncedEmail)
  const { data } = useQuery({
    queryKey: ['contacts', 'duplicates', { name: debouncedName, email: debouncedEmail, excludeId }],
    queryFn: () => findDuplicateContacts(api, { name: debouncedName, email: debouncedEmail, excludeId }),
    enabled,
  })
  return enabled ? (data ?? []) : []
}

// Fold the duplicate into the survivor; the duplicate is archived. Returns the
// survivor as it is now.
export const mergeContact = (api: Api, survivorId: string, duplicateId: string) =>
  unwrap(
    api.POST('/contacts/{contact_id}/merge', {
      params: { path: { contact_id: survivorId } },
      body: { duplicate_id: duplicateId },
    }),
  )

export const createContact = (api: Api, body: ContactCreate) => unwrap(api.POST('/contacts/', { body }))

// Every field is sent, so a field emptied in the form is cleared (null).
// `version` makes the save conditional — see useEditVersion (#142).
export const updateContact = (api: Api, id: string, body: ContactCreate, version?: number) =>
  unwrap(api.PATCH('/contacts/{contact_id}', { params: { path: { contact_id: id } }, body: { ...body, version } }))

export const deleteContact = (api: Api, id: string) =>
  unwrap(api.DELETE('/contacts/{contact_id}', { params: { path: { contact_id: id } } }))

export const archiveContact = (api: Api, id: string) =>
  unwrap(api.POST('/contacts/{contact_id}/archive', { params: { path: { contact_id: id } } }))

export const restoreContact = (api: Api, id: string) =>
  unwrap(api.POST('/contacts/{contact_id}/restore', { params: { path: { contact_id: id } } }))

export async function importContactsVcard(api: Api, file: File): Promise<VCardImportSummary> {
  const form = new FormData()
  form.append('file', file)
  return unwrap(
    api.POST('/contacts/import/vcard', {
      body: {} as never,
      bodySerializer: () => form,
    }),
  )
}

// The cards are behind the login, so they are fetched with the token as blobs
// and saved from there, like a document's file.
export async function exportContactVcard(api: Api, contactId: string, filename = 'contact.vcf') {
  const blob = (await unwrap(
    api.GET('/contacts/{contact_id}/vcard', {
      params: { path: { contact_id: contactId } },
      parseAs: 'blob',
    }),
  )) as unknown as Blob
  saveBlob(blob, filename)
}

export async function exportAllContactsVcard(api: Api, archived = false) {
  const blob = (await unwrap(
    api.GET('/contacts/vcard', {
      params: { query: { archived } },
      parseAs: 'blob',
    }),
  )) as unknown as Blob
  saveBlob(blob, archived ? 'contacts-archived.vcf' : 'contacts.vcf')
}

// A contact write changes every contact list, and the contact count on its
// organization (old and new, after a move), so organizations go too.
export const invalidateContacts = (queryClient: QueryClient) =>
  Promise.all([
    queryClient.invalidateQueries({ queryKey: ['contacts'] }),
    queryClient.invalidateQueries({ queryKey: ['organizations'] }),
    invalidateTags(queryClient),
    // The interval, the archive and the do-not-contact flag decide who is due.
    queryClient.invalidateQueries({ queryKey: ['keep-in-touch'] }),
  ])

// The tabs of the contact page; the open one is in its URL as `?tab=`.
export const contactTabs = ['timeline', 'tasks', 'interactions', 'deals', 'documents'] as const
export type ContactTab = (typeof contactTabs)[number]
