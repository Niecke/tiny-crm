import { Link, type LinkProps } from '@tanstack/react-router'
import type { AttentionRow } from '../api/types'

// A count of records that need attention, linked to the list behind it.
export function AttentionItem({
  row,
  label,
  hint,
  link,
  tone = 'warning',
}: {
  row: AttentionRow
  label: string
  hint?: string
  link: Pick<LinkProps, 'to' | 'search'>
  tone?: 'warning' | 'danger'
}) {
  return (
    <li className="numbers-attention-row" data-tone={row.count > 0 ? tone : undefined}>
      <span className="queue-count">{row.count}</span>
      <span className="row-main">
        <Link {...link} className="row-link">
          {label}
        </Link>
        {hint && <span className="row-meta">{hint}</span>}
      </span>
    </li>
  )
}
