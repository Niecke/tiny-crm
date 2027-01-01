import { useQuery } from '@tanstack/react-query'
import { Link, useRouteContext } from '@tanstack/react-router'
import { linkedDealsQuery, stageLabel, stageTone, valueSummary } from '../../deals'
import { formatDay } from '../../format'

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
        <ul className="rows">
          {deals.data.items.map((d) => (
            <li
              key={d.id}
              className="deal-row"
              style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}
            >
              <span className="row-main">
                <Link to="/deals/$dealId" params={{ dealId: d.id }} className="row-link">
                  {d.title}
                </Link>
                <span className="row-meta">
                  {valueSummary(d) ?? '—'}
                  {d.expected_close_date ? ` · Expected close ${formatDay(d.expected_close_date)}` : ''}
                </span>
              </span>
              <span className="badge" data-tone={stageTone(d.stage)}>
                {stageLabel(d.stage)}
              </span>
            </li>
          ))}
        </ul>
      )}
    </>
  )
}
