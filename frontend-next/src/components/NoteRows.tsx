import { Link } from '@tanstack/react-router'
import type { NoteRead } from '../api/types'
import { formatDate } from '../format'
import { type NoteFilters, noteRest } from '../notes'

// Notes as rows: the first line, a preview of the rest, what they are linked to
// and when they were written. On a record's own page the link back to that
// record is left out. `search` is the notes list's own, so that the note's page
// can lead back to it.
export function NoteRows({
  notes,
  hideAbout,
  search,
}: {
  notes: NoteRead[]
  hideAbout?: 'organization' | 'deal'
  search?: NoteFilters
}) {
  return (
    <ul className="rows">
      {notes.map((n) => {
        const rest = noteRest(n.body)
        const organization = hideAbout !== 'organization' && n.organization_id
        const deal = hideAbout !== 'deal' && n.deal_id
        return (
          <li key={n.id}>
            <span className="row-main">
              <Link to="/notes/$noteId" params={{ noteId: n.id }} search={search} className="row-link note-title">
                {n.title}
              </Link>
              {rest && <span className="row-meta note-preview">{rest}</span>}
              {(n.contact_id || organization || deal) && (
                <span className="row-meta chips">
                  {n.contact_id && (
                    <Link to="/contacts/$contactId" params={{ contactId: n.contact_id }}>
                      {n.contact_name}
                    </Link>
                  )}
                  {organization && (
                    <Link to="/organizations/$organizationId" params={{ organizationId: organization }}>
                      {n.organization_name}
                    </Link>
                  )}
                  {deal && (
                    <Link to="/deals/$dealId" params={{ dealId: deal }}>
                      {n.deal_title}
                    </Link>
                  )}
                </span>
              )}
            </span>
            <span className="row-side muted">{formatDate(n.created_at)}</span>
          </li>
        )
      })}
    </ul>
  )
}
