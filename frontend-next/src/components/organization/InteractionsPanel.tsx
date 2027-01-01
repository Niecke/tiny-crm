import { useQuery } from '@tanstack/react-query'
import { Link, useRouteContext } from '@tanstack/react-router'
import { useState } from 'react'
import { PAGE_SIZE } from '../../contacts'
import { organizationInteractionsQuery, type useToggleHappened } from '../../interactions'
import { InteractionList } from '../InteractionList'
import { Pagination } from '../ui/Pagination'

// The organization page's "Interactions" tab: what is logged on the company or
// on one of its contacts, who it was with on the row.
export function InteractionsPanel({
  organizationId,
  toggling,
  now,
}: {
  organizationId: string
  // Held by the page, so a failed save is still said after a tab switch.
  toggling: ReturnType<typeof useToggleHappened>
  now: number
}) {
  const { api } = useRouteContext({ from: '/_authed' })
  const [page, setPage] = useState(1)
  const interactions = useQuery({
    ...organizationInteractionsQuery(api, organizationId, page),
    refetchOnMount: false,
  })
  const { toggle, pendingId, error: toggleError } = toggling

  return (
    <>
      <div className="tab-toolbar">
        <Link to="/interactions/new" search={{ organizationId }} className="button button-quiet">
          Log interaction
        </Link>
      </div>
      {toggleError && (
        <p className="form-error" role="alert">
          Could not update the interaction: {toggleError.message}
        </p>
      )}
      {interactions.isPending ? (
        <p className="muted">Loading…</p>
      ) : interactions.error ? (
        <p className="form-error">{interactions.error.message}</p>
      ) : interactions.data.items.length === 0 && page === 1 ? (
        <p className="muted">Nothing logged yet.</p>
      ) : (
        <>
          <InteractionList
            items={interactions.data.items}
            onToggle={toggle}
            pendingId={pendingId}
            now={now}
            compact
            followUpOrganizationId={organizationId}
          />
          <Pagination
            page={page}
            pageSize={PAGE_SIZE}
            total={interactions.data.total}
            isStale={interactions.isPlaceholderData}
            onChange={setPage}
          />
        </>
      )}
    </>
  )
}
