import type { ReactNode } from 'react'
import { issueUrl } from '../metrics'

// One panel of the Numbers page. `id` is the anchor for a link such as
// /numbers#outreach.
export function Panel({
  id,
  title,
  when,
  children,
  pending,
}: {
  id?: string
  title: string
  when: string
  children: ReactNode
  pending?: boolean
}) {
  return (
    <section id={id} className="panel numbers-panel" data-pending={pending || undefined} aria-label={title}>
      <div className="panel-header numbers-panel-header">
        <h2>{title}</h2>
        <span className="numbers-when">{when}</span>
      </div>
      <div className="panel-body numbers-panel-body">{children}</div>
    </section>
  )
}

// A figure that is planned and cannot be computed yet: a static skeleton in
// the shape it will take, and the issue it waits on.
export function Pending({ what, why, issue, lines = 2 }: { what: string; why: string; issue: number; lines?: number }) {
  return (
    <div className="pending">
      <div className="skeleton" aria-hidden="true">
        {Array.from({ length: lines }, (_, i) => (
          <span key={i} className="skeleton-line" style={{ width: `${90 - i * 22}%` }} />
        ))}
      </div>
      <p className="small">
        <strong>{what}</strong> <span className="muted">· not measured yet. {why}</span>{' '}
        <a href={issueUrl(issue)} target="_blank" rel="noreferrer">
          #{issue}
        </a>
      </p>
    </div>
  )
}
