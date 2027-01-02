import { Link } from '@tanstack/react-router'
import type { DealRead } from '../api/types'
import { isDecided, stageLabel, stageTone, valueSummary } from '../deals'
import { formatDay, localDay } from '../format'

// Deals as rows on a record page's tab: title, value, when, and the stage.
export function DealRows({
  deals,
  showContact,
}: {
  deals: DealRead[]
  // On an organization's page, which spans several people: also who the deal is
  // with, and when a decided one was closed instead of its expected close.
  showContact?: boolean
}) {
  return (
    <ul className="rows">
      {deals.map((d) => {
        const closed = showContact && isDecided(d.stage) && d.closed_at
        return (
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
                {closed
                  ? ` · Closed ${formatDay(localDay(closed))}`
                  : d.expected_close_date
                    ? ` · Expected close ${formatDay(d.expected_close_date)}`
                    : ''}
                {showContact && d.contact_name ? ` · ${d.contact_name}` : ''}
              </span>
            </span>
            <span className="badge" data-tone={stageTone(d.stage)}>
              {stageLabel(d.stage)}
            </span>
          </li>
        )
      })}
    </ul>
  )
}
