import { useQuery } from '@tanstack/react-query'
import { Link, useRouteContext } from '@tanstack/react-router'
import { useState } from 'react'
import { isOverdue, linkedProfilesQuery, statusLabel, todayIso } from '../profiles'
import { formatDay } from '../format'
import { Rows } from './RecordPage'

// "Profiles & listings" on an organization or contact page (#110): where the
// agency lists you, with its status and when it was last reviewed.
export function LinkedProfiles({ link }: { link: { organization_id: string } | { contact_id: string } }) {
  const { api } = useRouteContext({ from: '/_authed' })
  const profiles = useQuery(linkedProfilesQuery(api, link))
  const [today] = useState(() => todayIso())

  return (
    <section className="panel record-notes linked-profiles" aria-label="Profiles & listings">
      <h2 className="record-notes-title">Profiles &amp; listings</h2>
      <Rows query={profiles} empty="None linked.">
        {(p) => (
          <li key={p.id}>
            <span className="row-main">
              <Link to="/profiles/$profileId" params={{ profileId: p.id }} className="row-link">
                {p.name}
              </Link>
              <span className="row-meta">
                {statusLabel(p.status)} ·{' '}
                {p.last_reviewed_on ? `reviewed ${formatDay(p.last_reviewed_on)}` : 'never reviewed'}
              </span>
            </span>
            {isOverdue(p, today) && (
              <span className="badge row-side" data-tone="warning">
                overdue
              </span>
            )}
          </li>
        )}
      </Rows>
    </section>
  )
}
