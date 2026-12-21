import { keepPreviousData, type QueryClient, queryOptions } from '@tanstack/react-query'
import { type Api, unwrap } from './api/client'
import type {
  SequenceEnrollmentRead,
  SequenceEnrollmentStepRead,
  SequenceStep,
  SequenceTemplateCreate,
  TaskSequenceRead,
} from './api/types'
import { PAGE_SIZE } from './contacts'
import { formatDay } from './format'

// Outreach sequences (#548): a template of steps, and a deal running through
// one. Only the current step has a task; nothing is ever sent automatically.
export type Channel = SequenceStep['channel']
export type EndAction = NonNullable<SequenceTemplateCreate['end_action']>
type Status = SequenceEnrollmentRead['status']
type Tone = 'success' | 'warning' | 'accent' | 'danger' | undefined

export const channelOptions: { value: Channel; label: string }[] = [
  { value: 'letter', label: 'Letter' },
  { value: 'linkedin_request', label: 'LinkedIn request' },
  { value: 'linkedin_message', label: 'LinkedIn message' },
  { value: 'email', label: 'Email' },
  { value: 'call', label: 'Call' },
  { value: 'other', label: 'Other' },
]
export const channelLabel = (c: string) => channelOptions.find((o) => o.value === c)?.label ?? c

export const endActionOptions: { value: EndAction; label: string }[] = [
  { value: 'none', label: 'Leave the deal as it is' },
  { value: 'lost', label: 'Set the deal to lost (no response)' },
]

export const PLACEHOLDERS = ['{contact}', '{organization}', '{deal}']
// A step's title as the task shows it: the same fallbacks as the backend.
export function fillPlaceholders(
  text: string,
  e: Pick<SequenceEnrollmentRead, 'contact_name' | 'organization_name' | 'deal_title'>,
) {
  const who = e.contact_name ?? e.organization_name ?? e.deal_title
  return text
    .replaceAll('{contact}', who)
    .replaceAll('{organization}', e.organization_name ?? e.deal_title)
    .replaceAll('{deal}', e.deal_title)
}

export const MAX_STEPS = 20
export const DEFAULT_REVISIT_DAYS = 180

export const statusLabel = (s: Status) =>
  ({
    active: 'Running',
    completed: 'Finished',
    replied: 'Replied',
    advanced: 'Deal moved on',
    stopped: 'Stopped',
  })[s]

export const statusTone = (s: Status): Tone =>
  s === 'replied' ? 'success' : s === 'active' ? 'accent' : s === 'stopped' ? 'warning' : undefined

const reasonLabel = (reason: SequenceEnrollmentRead['end_reason']) =>
  reason ? ({ manual: 'by hand', lost: 'deal lost', deal_archived: 'deal archived', do_not_contact: 'do not contact' })[reason] : null

// "Stopped by hand", "Replied", "Finished": how an ended sequence is described.
export const endedLabel = (e: Pick<SequenceEnrollmentRead, 'status' | 'end_reason'>) => {
  const reason = reasonLabel(e.end_reason)
  return reason ? `${statusLabel(e.status)} (${reason})` : statusLabel(e.status)
}

const skipReasonLabel = (reason: SequenceEnrollmentStepRead['skip_reason']) =>
  reason ? ({ manual: 'skipped', previous_skipped: 'skipped: previous step skipped', email_not_allowed: 'skipped: no basis to email' })[reason] : 'skipped'

export const stepStateLabel = (step: SequenceEnrollmentStepRead) =>
  ({
    pending: 'later',
    open: 'now',
    done: 'done',
    skipped: skipReasonLabel(step.skip_reason),
    cancelled: 'cancelled',
  })[step.status]

// "Step 2 of 6".
export const stepLabel = (e: Pick<SequenceEnrollmentRead, 'current_position' | 'step_count'>) =>
  e.current_position === null || e.current_position === undefined ? null : `Step ${e.current_position} of ${e.step_count}`

// What ticking off a sequence task did, in a sentence for the notice.
export function sequenceNotice(sequence: TaskSequenceRead): string {
  const name = sequence.template_name
  if (sequence.next_task) {
    const due = sequence.next_task.due_date ? `, due ${formatDay(sequence.next_task.due_date.slice(0, 10))}` : ''
    return `${name}: next step “${sequence.next_task.title}”${due}.`
  }
  if (sequence.deal_lost) return `${name} has run out. The deal is now lost (no response).`
  if (sequence.status === 'completed') return `${name} has run out.`
  return `${name} ended: ${statusLabel(sequence.status).toLowerCase()}.`
}

export const emptyStep = (): SequenceStep => ({
  offset_days: 7,
  channel: 'letter',
  title: 'Follow up with {contact}',
  note: null,
  only_if_previous_done: false,
})

export const templatesQuery = (api: Api) =>
  queryOptions({
    queryKey: ['sequences', 'templates'],
    queryFn: () => unwrap(api.GET('/sequences/templates', { params: { query: { limit: 200 } } })),
  })

export const createTemplate = (api: Api, body: SequenceTemplateCreate) =>
  unwrap(api.POST('/sequences/templates', { body }))

export const updateTemplate = (api: Api, id: string, body: SequenceTemplateCreate, version: number) =>
  unwrap(
    api.PATCH('/sequences/templates/{template_id}', { params: { path: { template_id: id } }, body: { ...body, version } }),
  )

export const deleteTemplate = (api: Api, id: string) =>
  unwrap(api.DELETE('/sequences/templates/{template_id}', { params: { path: { template_id: id } } }))

export type EnrollmentFilters = { status?: Status; page?: number }

// Running sequences by step, then by due date: the server's order.
export const enrollmentsQuery = (api: Api, { status = 'active', page = 1 }: EnrollmentFilters = {}) =>
  queryOptions({
    queryKey: ['sequences', 'enrollments', { status, page }],
    queryFn: () =>
      unwrap(
        api.GET('/sequences/enrollments', {
          params: { query: { status, skip: (page - 1) * PAGE_SIZE, limit: PAGE_SIZE } },
        }),
      ),
    placeholderData: keepPreviousData,
  })

// Every sequence a deal has had, newest first.
export const dealEnrollmentsQuery = (api: Api, dealId: string) =>
  queryOptions({
    queryKey: ['sequences', 'deal', dealId],
    queryFn: () => unwrap(api.GET('/sequences/enrollments', { params: { query: { deal_id: dealId, limit: 20 } } })),
  })

export const startSequence = (api: Api, body: { sequence_template_id: string; deal_id: string }) =>
  unwrap(api.POST('/sequences/enrollments', { body }))

export const skipStep = (api: Api, id: string) =>
  unwrap(api.POST('/sequences/enrollments/{enrollment_id}/skip', { params: { path: { enrollment_id: id } } }))

export const stopSequence = (api: Api, id: string) =>
  unwrap(api.POST('/sequences/enrollments/{enrollment_id}/stop', { params: { path: { enrollment_id: id } } }))

// A sequence write creates, archives or completes tasks and can lose or move a
// deal; a task tick can advance a sequence. Both directions invalidate both.
export const invalidateSequences = (queryClient: QueryClient) =>
  Promise.all([
    queryClient.invalidateQueries({ queryKey: ['sequences'] }),
    queryClient.invalidateQueries({ queryKey: ['tasks'] }),
    queryClient.invalidateQueries({ queryKey: ['deals'] }),
    queryClient.invalidateQueries({ queryKey: ['briefing'] }),
    queryClient.invalidateQueries({ queryKey: ['metrics'] }),
  ])
