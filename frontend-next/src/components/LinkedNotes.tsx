import { useQuery } from '@tanstack/react-query'
import { useRouteContext } from '@tanstack/react-router'
import { useState } from 'react'
import { PAGE_SIZE } from '../contacts'
import { linkedNotesQuery } from '../notes'
import { NoteRows } from './NoteRows'
import { type NoteLink, QuickNoteDialog } from './QuickNote'
import { Button } from './ui/Button'
import { Pagination } from './ui/Pagination'

// The "Notes" tab of an organization or deal page. The page loads the same
// query for the tab's count, so it is not fetched again when the tab opens.
export function LinkedNotes({
  link,
  alsoLink,
}: {
  link: NoteLink
  // Filed on a new note as well, but not what the list is filtered by.
  alsoLink?: Pick<NoteLink, 'contact' | 'organization'>
}) {
  const { api } = useRouteContext({ from: '/_authed' })
  const [adding, setAdding] = useState(false)
  // Not in the URL: the record page's address stays about the record.
  const [page, setPage] = useState(1)
  const notes = useQuery({
    ...linkedNotesQuery(api, { organization_id: link.organization?.id, deal_id: link.deal?.id }, page),
    refetchOnMount: false,
  })

  return (
    <>
      <div className="tab-toolbar">
        <Button variant="quiet" onPress={() => setAdding(true)}>
          Add note
        </Button>
      </div>
      {notes.isPending ? (
        <p className="muted">Loading…</p>
      ) : notes.error ? (
        <p className="form-error">{notes.error.message}</p>
      ) : notes.data.items.length === 0 && page === 1 ? (
        <p className="muted">No notes yet.</p>
      ) : (
        <>
          <NoteRows notes={notes.data.items} hideAbout={link.deal ? 'deal' : 'organization'} />
          <Pagination
            page={page}
            pageSize={PAGE_SIZE}
            total={notes.data.total}
            isStale={notes.isPlaceholderData}
            onChange={setPage}
          />
        </>
      )}
      <QuickNoteDialog isOpen={adding} onOpenChange={setAdding} link={{ ...alsoLink, ...link }} />
    </>
  )
}
