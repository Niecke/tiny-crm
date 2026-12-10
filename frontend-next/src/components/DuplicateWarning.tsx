import type { ReactNode } from 'react'
import type { ContactRead } from '../api/types'

// "Possibly already a contact": the people a form is about to file again
// (#141). Shown, never enforced — the person typing decides. Each match gets
// an action of the caller's choosing: switch to it, or open it.
export function DuplicateWarning({
  matches,
  action,
}: {
  matches: ContactRead[]
  action: (contact: ContactRead) => ReactNode
}) {
  if (matches.length === 0) return null
  return (
    <div className="notice duplicate-warning" role="status">
      <p>Possibly already a contact:</p>
      <ul>
        {matches.map((c) => {
          const meta = [c.organization_name, c.email].filter(Boolean).join(' · ')
          return (
            <li key={c.id}>
              <span>
                <strong>{c.name}</strong>
                {meta && <span className="small"> · {meta}</span>}
              </span>
              {action(c)}
            </li>
          )
        })}
      </ul>
    </div>
  )
}
