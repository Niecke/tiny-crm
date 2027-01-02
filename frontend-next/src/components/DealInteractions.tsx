import { useQuery } from '@tanstack/react-query'
import { Link } from '@tanstack/react-router'
import type { Api } from '../api/client'
import type { DealRead } from '../api/types'
import { linkedInteractionsQuery, useToggleHappened } from '../interactions'
import { InteractionList } from './InteractionList'

// The deal page's "Interactions" tab.
export function DealInteractions({ api, dealId, deal, now }: { api: Api; dealId: string; deal: DealRead; now: number }) {
  const interactions = useQuery({ ...linkedInteractionsQuery(api, { deal_id: dealId }), refetchOnMount: false })
  const happened = useToggleHappened(api, deal.id)
  // What is logged here belongs to the deal's contact and organization too.
  const links = {
    dealId: deal.id,
    contactId: deal.contact_id ?? undefined,
    organizationId: deal.organization_id ?? undefined,
  }

  return (
    <>
      <div className="tab-toolbar">
        <Link to="/interactions/new" search={{ ...links, log: 'call' }} className="button button-quiet">
          Log call
        </Link>
        <Link to="/interactions/new" search={links} className="button button-quiet">
          Log interaction
        </Link>
      </div>
      {interactions.isPending ? (
        <p className="muted">Loading…</p>
      ) : interactions.error ? (
        <p className="form-error">{interactions.error.message}</p>
      ) : interactions.data.items.length === 0 ? (
        <p className="muted">Nothing logged here yet.</p>
      ) : (
        <InteractionList
          items={interactions.data.items}
          onToggle={happened.toggle}
          pendingId={happened.pendingId}
          now={now}
          compact
          deal={deal}
        />
      )}
    </>
  )
}
