import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useRouteContext } from '@tanstack/react-router'
import { type ReactNode, useState } from 'react'
import type {
  ContactRead,
  DealRead,
  InteractionRead,
  LeadRead,
  OrganizationRead,
  ProfileRead,
  ProjectRead,
  ProposalEntity,
  ProposalRead,
  TaskRead,
} from '../api/types'
import { formatDateTime } from '../format'
import { categoryLabel, verdictLabel } from '../leads'
import { safeUrl } from '../watches'
import {
  type Approval,
  type FieldSource,
  actionTitle,
  diffRows,
  fieldLabel,
  shortUrl,
  targetRecord,
} from '../proposals'
import { ContactForm } from './ContactForm'
import { DealForm } from './DealForm'
import { InteractionForm } from './InteractionForm'
import { LeadForm } from './LeadForm'
import { Markdown } from './Markdown'
import { OrganizationForm } from './OrganizationForm'
import { ProfileForm } from './ProfileForm'
import { ProjectForm } from './ProjectForm'
import { SequenceEnrollmentForm } from './SequenceEnrollmentForm'
import { TaskForm } from './TaskForm'
import { Button } from './ui/Button'
import { Modal } from './ui/Modal'
import { TextField } from './ui/TextField'

type Labels = Record<string, string>

// One proposal, as a card: what the agent wants, why, and how to decide.
// A create shows the record it would make; an update shows Current beside
// Proposed, with the rows that really change picked out; an archive says which
// record it would put away.
export function ProposalCard({
  proposal,
  labels,
  pendingIds,
  error,
  onApprove,
  onReject,
}: {
  proposal: ProposalRead
  labels: Labels
  // entity_ids reserved by the pending creates in view; tells a pending parent from a real record.
  pendingIds?: ReadonlySet<string>
  error?: string
  onApprove: (proposal: ProposalRead, approval?: Approval) => void
  onReject: (proposal: ProposalRead, reason: string) => void
}) {
  const [editing, setEditing] = useState(false)
  const [rejecting, setRejecting] = useState(false)
  const pending = proposal.status === 'pending'
  const version = proposal.current?.version
  const approvedAs = typeof version === 'number' ? { version } : undefined

  return (
    <li className="proposal-card panel" data-status={proposal.status}>
      <div className="panel-body">
        <header className="proposal-head">
          <h2 className="proposal-title">
            {actionTitle(proposal)}
            {proposal.target_label && (
              <>
                {' · '}
                <em>{proposal.target_label}</em>
              </>
            )}
          </h2>
          <span className="muted small">{formatDateTime(proposal.created_at)}</span>
        </header>

        <blockquote className="proposal-reason">{proposal.reason}</blockquote>
        <p className="muted small">
          via{' '}
          <strong>{proposedBy(proposal)}</strong>
          {proposal.interaction_id && (
            <>
              {' · '}
              <Link to="/interactions/$interactionId" params={{ interactionId: proposal.interaction_id }}>
                Open the mail
              </Link>
            </>
          )}
        </p>

        {proposal.depends_on.length > 0 && <Dependencies proposal={proposal} labels={labels} pendingIds={pendingIds} />}

        <ProposalBody proposal={proposal} labels={labels} />

        {error && (
          <p className="form-error" role="alert">
            {error}
          </p>
        )}

        {pending ? (
          <div className="form-actions proposal-actions">
            {proposal.depends_on.length > 0 && (
              <span className="muted small">
                Also approves at least {proposal.depends_on.length} pending{' '}
                {proposal.depends_on.length === 1 ? 'proposal' : 'proposals'}
              </span>
            )}
            <Button onPress={() => onApprove(proposal, approvedAs)}>Approve</Button>
            {proposal.action !== 'archive' && (
              <Button variant="quiet" onPress={() => setEditing(true)}>
                Edit
              </Button>
            )}
            <Button variant="quiet" onPress={() => setRejecting(true)}>
              Reject
            </Button>
          </div>
        ) : (
          <Outcome proposal={proposal} />
        )}
      </div>

      {editing && (
        <EditDialog
          proposal={proposal}
          labels={labels}
          onClose={() => setEditing(false)}
          onSave={(approval) => {
            setEditing(false)
            onApprove(proposal, approval)
          }}
        />
      )}
      <RejectDialog
        isOpen={rejecting}
        onClose={() => setRejecting(false)}
        onReject={(reason) => {
          setRejecting(false)
          onReject(proposal, reason)
        }}
      />
    </li>
  )
}

function proposedBy({ source, token_name }: ProposalRead): string {
  if (source === 'research') return 'AI research'
  if (source === 'mail-ai') return 'mail-ai'
  return token_name ?? 'a deleted token'
}

// The records this one builds on, which exist only as pending proposals: the
// ids in the payload that a pending create in view reserved.
function Dependencies({
  proposal,
  labels,
  pendingIds,
}: {
  proposal: ProposalRead
  labels: Labels
  pendingIds?: ReadonlySet<string>
}) {
  const payload = proposal.applied_payload ?? proposal.proposed_payload
  const names = Object.entries(payload)
    .filter(([field]) => /_ids?$/.test(field))
    .flatMap(([, value]) => (Array.isArray(value) ? value : [value]))
    .filter((id): id is string => typeof id === 'string' && !!pendingIds?.has(id) && id in labels)
    .map((id) => labels[id])
  return (
    <p className="muted small proposal-depends">
      Depends on: {names.length ? names.join(', ') : `${proposal.depends_on.length} pending proposal(s)`}
    </p>
  )
}

function ProposalBody({ proposal, labels }: { proposal: ProposalRead; labels: Labels }) {
  if (proposal.action === 'archive') {
    return (
      <p>
        Put <strong>{proposal.target_label ?? `this ${proposal.entity_type}`}</strong> away. It leaves every list, and
        can be restored.
      </p>
    )
  }
  if (proposal.entity_type === 'lead_candidate') return <LeadPreview proposal={proposal} />
  const rows = diffRows(proposal, labels)
  if (proposal.action === 'create') {
    return (
      <dl className="proposal-fields">
        {rows.map((row) => (
          <div key={row.field}>
            <dt>{row.field}</dt>
            <dd>
              {row.proposed}
              <SourceLink source={row.source} />
            </dd>
          </div>
        ))}
      </dl>
    )
  }
  return (
    <table className="proposal-diff">
      <colgroup>
        <col className="proposal-diff-field" />
        <col />
        <col />
      </colgroup>
      <thead>
        <tr>
          <th scope="col">Field</th>
          <th scope="col">Current</th>
          <th scope="col">Proposed</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((row) => (
          <tr key={row.field} data-changed={row.changed || undefined}>
            <th scope="row" title={row.field}>{row.field}</th>
            <td data-label="Current">{row.current}</td>
            <td data-label="Proposed">
              {row.proposed}
              <SourceLink source={row.source} />
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}

// Where a researched value was read, to check it with one click. A
// classification is not on the page as such, only derived from it.
function SourceLink({ source }: { source?: FieldSource }) {
  if (!source) return null
  return (
    <div className="proposal-source muted small">
      {source.verified ? 'Source' : 'Derived from'}:{' '}
      <a href={safeUrl(source.url)} target="_blank" rel="noreferrer" title={source.url}>
        {shortUrl(source.url)}
      </a>
    </div>
  )
}

// A lead candidate create, every proposed field: labels for verdict and
// category, the source URL as a link, the report as Markdown.
function LeadPreview({ proposal }: { proposal: ProposalRead }) {
  const values = proposal.applied_payload ?? proposal.proposed_payload
  const { entry_angle: report, source_url: url, verdict, category, ...rest } = values
  const text = (value: unknown) => (value === null || value === undefined || value === '' ? '—' : String(value))
  const rows: [string, ReactNode][] = Object.entries(rest).map(([key, value]) => [fieldLabel(proposal.entity_type, key), text(value)])
  if (verdict !== undefined) rows.push(['Verdict', typeof verdict === 'string' ? verdictLabel(verdict) : '—'])
  if (category !== undefined) rows.push(['Category', typeof category === 'string' ? categoryLabel(category) : '—'])
  if (url !== undefined) {
    rows.push([
      'Source URL',
      typeof url === 'string' && url ? (
        <a href={safeUrl(url)} target="_blank" rel="noreferrer">
          {url}
        </a>
      ) : (
        '—'
      ),
    ])
  }
  return (
    <>
      <dl className="proposal-fields">
        {rows.map(([field, value]) => (
          <div key={field}>
            <dt>{field}</dt>
            <dd>{value}</dd>
          </div>
        ))}
      </dl>
      {typeof report === 'string' && report && (
        <div className="proposal-report">
          <h3 className="proposal-report-title">Report</h3>
          <Markdown>{report}</Markdown>
        </div>
      )}
    </>
  )
}

const recordLinks: Record<Exclude<ProposalEntity, 'sequence_enrollment'>, (id: string) => ReactNode> = {
  contact: (id: string) => <Link to="/contacts/$contactId" params={{ contactId: id }}>Open the contact</Link>,
  organization: (id: string) => (
    <Link to="/organizations/$organizationId" params={{ organizationId: id }}>
      Open the organization
    </Link>
  ),
  deal: (id: string) => <Link to="/deals/$dealId" params={{ dealId: id }}>Open the deal</Link>,
  task: (id: string) => <Link to="/tasks/$taskId" params={{ taskId: id }}>Open the task</Link>,
  lead_candidate: (id: string) => <Link to="/leads/$leadId" params={{ leadId: id }}>Open the lead</Link>,
  interaction: (id: string) => (
    <Link to="/interactions/$interactionId" params={{ interactionId: id }}>
      Open the interaction
    </Link>
  ),
  profile: (id: string) => <Link to="/profiles/$profileId" params={{ profileId: id }}>Open the profile</Link>,
  project: (id: string) => <Link to="/projects/$projectId" params={{ projectId: id }}>Open the project</Link>,
}

// What became of a decided proposal.
function Outcome({ proposal }: { proposal: ProposalRead }) {
  if (proposal.status === 'approved') {
    return (
      <p className="proposal-outcome">
        <span className="badge" data-tone="success">
          Approved
        </span>{' '}
        {proposal.applied_payload && <span className="muted">after your edit · </span>}
        {proposal.entity_type === 'sequence_enrollment'
          ? (() => {
              // The record made is the enrollment, which has no page: link its deal.
              const dealId = (proposal.applied_payload ?? proposal.proposed_payload).deal_id
              return typeof dealId === 'string' ? recordLinks.deal(dealId) : null
            })()
          : proposal.target_id && recordLinks[proposal.entity_type](proposal.target_id)}
      </p>
    )
  }
  return (
    <p className="proposal-outcome">
      <span className="badge" data-tone="danger">
        {proposal.status === 'invalid' ? 'Invalid' : 'Rejected'}
      </span>{' '}
      {proposal.rejection_reason && <span className="muted">“{proposal.rejection_reason}”</span>}
    </p>
  )
}

function RejectDialog({
  isOpen,
  onClose,
  onReject,
}: {
  isOpen: boolean
  onClose: () => void
  onReject: (reason: string) => void
}) {
  const [reason, setReason] = useState('')
  return (
    <Modal title="Reject proposal" isOpen={isOpen} onOpenChange={(open) => !open && onClose()}>
      <form
        className="form"
        onSubmit={(e) => {
          e.preventDefault()
          onReject(reason.trim())
          setReason('')
        }}
      >
        <TextField
          label="Note for the agent (optional)"
          value={reason}
          onChange={setReason}
          rows={3}
          maxLength={2000}
          autoFocus
        />
        <div className="form-actions">
          <Button variant="quiet" onPress={onClose}>
            Cancel
          </Button>
          <Button type="submit">Reject</Button>
        </div>
      </form>
    </Modal>
  )
}

// The entity's own form, prefilled with the record (for an update) and the
// proposal on top of it. Saving it approves with what the form holds.
function EditDialog({
  proposal,
  labels,
  onClose,
  onSave,
}: {
  proposal: ProposalRead
  labels: Labels
  onClose: () => void
  onSave: (approval: Approval) => void
}) {
  const { api } = useRouteContext({ from: '/_authed' })
  const queryClient = useQueryClient()
  const isUpdate = proposal.action === 'update' && proposal.target_id
  const target = useQuery({
    queryKey: ['proposals', 'target', proposal.entity_type, proposal.target_id],
    queryFn: () => targetRecord(queryClient, api, proposal.entity_type, proposal.target_id as string),
    enabled: Boolean(isUpdate),
    gcTime: 0,
  })

  let content: ReactNode
  if (isUpdate && target.isPending) content = <p className="muted">Loading…</p>
  else if (isUpdate && target.error) content = <p className="form-error">{target.error.message}</p>
  else {
    const base = (isUpdate ? target.data : undefined) as { version?: number } | undefined
    const save = (body: unknown) =>
      onSave({ payload: withUneditable(proposal, body as Record<string, unknown>), version: base?.version })
    content = (
      <EditForm
        proposal={proposal}
        initial={initialFor(proposal, base, labels)}
        onSubmit={save}
        cancel={
          <Button variant="quiet" onPress={onClose}>
            Cancel
          </Button>
        }
      />
    )
  }

  return (
    <Modal title={`Edit before approving: ${actionTitle(proposal).toLowerCase()}`} isOpen onOpenChange={(open) => !open && onClose()}>
      {content}
    </Modal>
  )
}

// Fields a proposal can carry that the entity's form does not send. Saving
// replaces the proposal's payload with the form body, so they are carried over:
// a proposed completion would otherwise be dropped (and the task never completed
// or rescheduled), and so would the links a form leaves to the record's page.
const uneditable: Partial<Record<ProposalEntity, string[]>> = {
  task: ['done', 'project_ids'],
  project: ['contact_ids', 'task_ids', 'document_ids'],
}

function withUneditable(proposal: ProposalRead, body: Record<string, unknown>): Record<string, unknown> {
  const proposed = proposal.proposed_payload
  const kept = (uneditable[proposal.entity_type] ?? []).filter((field) => field in proposed && !(field in body))
  return { ...body, ...Object.fromEntries(kept.map((field) => [field, proposed[field]])) }
}

// What the forms show beside the ids: the names are read-only mirrors on the
// Read schemas, and the proposal only holds ids.
const mirrors: Record<string, string> = {
  organization_id: 'organization_name',
  contact_id: 'contact_name',
  deal_id: 'deal_title',
  interaction_id: 'interaction_subject',
}

function initialFor(proposal: ProposalRead, base: object | undefined, labels: Labels): Record<string, unknown> {
  const payload = proposal.applied_payload ?? proposal.proposed_payload
  const initial: Record<string, unknown> = {
    // What a form reads without checking, which a create has no record to take from.
    tags: [],
    contact_ids: [],
    organization_ids: [],
    deal_ids: [],
    project_ids: [],
    ...base,
    ...payload,
  }
  for (const [idField, mirror] of Object.entries(mirrors)) {
    const id = initial[idField]
    if (typeof id === 'string' && labels[id]) initial[mirror] = labels[id]
  }
  return initial
}

function EditForm({
  proposal,
  initial,
  onSubmit,
  cancel,
}: {
  proposal: ProposalRead
  initial: Record<string, unknown>
  onSubmit: (body: unknown) => void
  cancel: ReactNode
}) {
  const common = { onSubmit, submitLabel: 'Save and approve', pending: false, error: null, cancel }
  switch (proposal.entity_type) {
    case 'contact':
      return <ContactForm {...common} initial={initial as unknown as ContactRead} />
    case 'organization':
      return <OrganizationForm {...common} initial={initial as unknown as OrganizationRead} />
    case 'deal':
      return <DealForm {...common} initial={initial as unknown as DealRead} />
    case 'task':
      return <TaskForm {...common} initial={initial as unknown as TaskRead} />
    case 'lead_candidate':
      return <LeadForm {...common} initial={initial as unknown as LeadRead} />
    case 'profile':
      return <ProfileForm {...common} initial={initial as unknown as ProfileRead} />
    case 'project':
      return (
        <ProjectForm
          {...common}
          initial={initial as unknown as ProjectRead}
          dealTitle={typeof initial.deal_title === 'string' ? initial.deal_title : undefined}
        />
      )
    case 'sequence_enrollment':
      return (
        <SequenceEnrollmentForm
          {...common}
          dealId={String(initial.deal_id ?? '')}
          dealTitle={typeof initial.deal_title === 'string' ? initial.deal_title : undefined}
          templateId={String(initial.sequence_template_id ?? '')}
        />
      )
    case 'interaction':
      return (
        <InteractionForm
          {...common}
          initial={initial as unknown as InteractionRead}
          creating={proposal.action === 'create'}
        />
      )
  }
}
