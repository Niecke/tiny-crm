import { useQuery } from '@tanstack/react-query'
import { Link, useRouteContext } from '@tanstack/react-router'
import { linkedDealsQuery } from '../../deals'
import { DealRows } from '../DealRows'

export function DealsPanel({ contactId }: { contactId: string }) {
  const { api } = useRouteContext({ from: '/_authed' })
  const deals = useQuery(linkedDealsQuery(api, { contact_id: contactId }))

  return (
    <>
      <div className="tab-toolbar">
        <Link to="/deals/new" search={{ contactId }} className="button button-quiet">
          New deal
        </Link>
      </div>
      {deals.isPending ? (
        <p className="muted">Loading…</p>
      ) : deals.error ? (
        <p className="form-error">{deals.error.message}</p>
      ) : deals.data.items.length === 0 ? (
        <p className="muted">No deals with this contact.</p>
      ) : (
        <DealRows deals={deals.data.items} />
      )}
    </>
  )
}
