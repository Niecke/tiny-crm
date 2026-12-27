import { useQuery } from '@tanstack/react-query'
import { Link, useRouteContext } from '@tanstack/react-router'
import { linkedInteractionsQuery, type useToggleHappened } from '../../interactions'
import { InteractionList } from '../InteractionList'

export function InteractionsPanel({
  contactId,
  interactionToggle,
  now,
}: {
  contactId: string
  interactionToggle: ReturnType<typeof useToggleHappened>
  now: number
}) {
  const { api } = useRouteContext({ from: '/_authed' })
  const interactions = useQuery(linkedInteractionsQuery(api, { contact_id: contactId }))
  const { toggle: toggleInteraction, pendingId: pendingInteraction, error: toggleInteractionError } = interactionToggle

  return (
    <>
      <div className="tab-toolbar">
        <Link to="/interactions/new" search={{ contactId }} className="button button-quiet">
          Log interaction
        </Link>
      </div>
      {toggleInteractionError && (
        <p className="form-error" role="alert">
          Could not update the interaction: {toggleInteractionError.message}
        </p>
      )}
      {interactions.isPending ? (
        <p className="muted">Loading…</p>
      ) : interactions.error ? (
        <p className="form-error">{interactions.error.message}</p>
      ) : interactions.data.items.length === 0 ? (
        <p className="muted">Nothing logged yet.</p>
      ) : (
        <>
          <InteractionList
            items={interactions.data.items}
            onToggle={toggleInteraction}
            pendingId={pendingInteraction}
            now={now}
            compact
            hideContacts
          />
          {interactions.data.total > interactions.data.items.length && (
            <p className="muted small">
              {interactions.data.total - interactions.data.items.length} older not shown.
            </p>
          )}
        </>
      )}
    </>
  )
}
