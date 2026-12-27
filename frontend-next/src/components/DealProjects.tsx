import { useQuery } from '@tanstack/react-query'
import { Link } from '@tanstack/react-router'
import type { Api } from '../api/client'
import type { DealRead } from '../api/types'
import { formatDay } from '../format'
import { dealProjectsQuery } from '../projects'

// The deal page's "Projects" tab.
export function DealProjects({ api, deal }: { api: Api; deal: DealRead }) {
  const projects = useQuery({ ...dealProjectsQuery(api, deal.id), refetchOnMount: false })

  return (
    projects.isPending ? (
      <p className="muted">Loading…</p>
    ) : projects.error ? (
      <p className="form-error">{projects.error.message}</p>
    ) : projects.data.items.length === 0 ? (
      <p className="muted">No project for this deal yet.</p>
    ) : (
      <ul className="rows">
        {projects.data.items.map((p) => (
          <li key={p.id}>
            <span className="row-main">
              <Link to="/projects/$projectId" params={{ projectId: p.id }} className="row-link cell-title">
                {p.name}
              </Link>
              <span className="row-meta">
                {p.end_date
                  ? `${formatDay(p.start_date)} – ${formatDay(p.end_date)}`
                  : `From ${formatDay(p.start_date)}`}
              </span>
            </span>
          </li>
        ))}
      </ul>
    )
  )
}
