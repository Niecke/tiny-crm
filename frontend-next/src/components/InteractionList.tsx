import { useQueries } from '@tanstack/react-query'
import { Link, useRouteContext } from '@tanstack/react-router'
import type { DealRead, InteractionRead } from '../api/types'
import { contactQuery } from '../contacts'
import { formatDateTime } from '../format'
import { isOverdueInteraction, isPlanned, kindLabel } from '../interactions'
import { DirectionArrow } from './DirectionArrow'
import { RecordName } from './LinksPicker'
import { Markdown } from './Markdown'
import { Button } from './ui/Button'

// Interactions as rows: what and when, who with, the notes, and the two things
// done to one from a list — mark it as happened, or turn it into a follow-up
// task. Used by the activity screen and every record page's tab.
export function InteractionList({
  items,
  onToggle,
  pendingId,
  now,
  compact,
  hideContacts,
  followUpOrganizationId,
  deal,
}: {
  items: InteractionRead[]
  onToggle: (i: InteractionRead) => void
  pendingId?: string
  // Fixed by the caller when its page opens.
  now: number
  // On a record page's tab: no notes or tags, the row is a pointer.
  compact?: boolean
  // On a contact's page, "with Jane" on every row says nothing.
  hideContacts?: boolean
  // On an organization's page: a follow-up goes to one of its people, so the
  // task shows up there.
  followUpOrganizationId?: string
  // On a deal's tab: a follow-up is about the deal, and with its contact when
  // the interaction names none.
  deal?: Pick<DealRead, 'id' | 'title' | 'contact_id' | 'contact_name'>
}) {
  return (
    <ul className="rows interaction-list">
      {items.map((i) => {
        const planned = isPlanned(i, now)
        const overdue = isOverdueInteraction(i, now)
        return (
          <li key={i.id} className="interaction-row" data-done={i.done || undefined}>
            <span className="row-main">
              <span>
                <DirectionArrow direction={i.direction} />{' '}
                <span className="badge kind-badge" data-kind={i.kind}>
                  {kindLabel(i.kind)}
                </span>{' '}
                <Link
                  to="/interactions/$interactionId"
                  params={{ interactionId: i.id }}
                  className="row-link"
                >
                  {i.subject}
                </Link>
              </span>
              <span className="row-meta">
                <span className={overdue ? 'late' : undefined}>{formatDateTime(i.occurred_at)}</span>
                {i.duration_minutes ? ` · ${i.duration_minutes} min` : ''}
                {planned && !i.done && ' · planned'}
                {overdue && ' · not marked as happened'}
                {!hideContacts && i.contact_ids.length > 0 && (
                  <>
                    {' · with '}
                    {i.contact_ids.map((id, n) => (
                      <span key={id}>
                        {n > 0 && ', '}
                        <Link to="/contacts/$contactId" params={{ contactId: id }} className="row-link">
                          <RecordName kind="contact" id={id} />
                        </Link>
                      </span>
                    ))}
                  </>
                )}
              </span>
              {!compact && i.notes && (
                <div className="interaction-notes">
                  <Markdown>{i.notes}</Markdown>
                </div>
              )}
              {!compact && i.tags.length > 0 && (
                <span className="chips">
                  {i.tags.map((t) => (
                    <span key={t} className="badge">
                      {t}
                    </span>
                  ))}
                </span>
              )}
            </span>
            <span className="row-actions">
              <FollowUpLink interaction={i} organizationId={followUpOrganizationId} deal={deal} />
              {/* Only offered while it is still open; undoing it is rare
                  enough to live in the form's Happened box. */}
              {!i.done && (
                <Button variant="quiet" onPress={() => onToggle(i)} isDisabled={pendingId === i.id || Boolean(i.archived_at)}>
                  Mark happened
                </Button>
              )}
            </span>
          </li>
        )
      })}
    </ul>
  )
}

function FollowUpLink({
  interaction,
  organizationId,
  deal,
}: {
  interaction: InteractionRead
  organizationId?: string
  deal?: Pick<DealRead, 'id' | 'title' | 'contact_id' | 'contact_name'>
}) {
  const { api } = useRouteContext({ from: '/_authed' })
  const ids = interaction.contact_ids
  // The same queries as the names on the row, so nothing extra is fetched.
  const people = useQueries({
    queries: (organizationId ? ids : []).map((id) => ({ ...contactQuery(api, id), staleTime: 300_000 })),
  })
  const theirs = people.find((p) => p.data?.organization_id === organizationId)?.data?.id
  // A click before the answer is in would take the wrong person along.
  if (!theirs && people.some((p) => p.isPending)) {
    return (
      <Button variant="quiet" isDisabled>
        Follow up
      </Button>
    )
  }
  return (
    <Link
      to="/tasks/new"
      search={{
        interactionId: interaction.id,
        interactionSubject: interaction.subject,
        contactId: theirs ?? ids[0] ?? deal?.contact_id ?? undefined,
        // Only with the deal's own contact: it is not the name of another.
        contactName: ids[0] ? undefined : (deal?.contact_name ?? undefined),
        dealId: deal?.id,
        dealTitle: deal?.title,
      }}
      className="button button-quiet"
    >
      Follow up
    </Link>
  )
}
