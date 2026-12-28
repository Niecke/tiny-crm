import { useQuery } from '@tanstack/react-query'
import { useRouteContext } from '@tanstack/react-router'
import { useState } from 'react'
import { linkedNotesQuery } from '../notes'
import { NoteRows } from './NoteRows'
import { type NoteLink, QuickNoteDialog } from './QuickNote'
import { Button } from './ui/Button'

// The "Notes" tab of an organization or deal page. The page loads the same
// query for the tab's count, so it is not fetched again when the tab opens.
export function LinkedNotes({ link }: { link: NoteLink }) {
  const { api } = useRouteContext({ from: '/_authed' })
  const [adding, setAdding] = useState(false)
  const notes = useQuery({
    ...linkedNotesQuery(api, { organization_id: link.organization?.id, deal_id: link.deal?.id }),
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
      ) : notes.data.items.length === 0 ? (
        <p className="muted">No notes yet.</p>
      ) : (
        <>
          <NoteRows notes={notes.data.items} hideAbout={link.deal ? 'deal' : 'organization'} />
          {notes.data.total > notes.data.items.length && (
            <p className="muted small">{notes.data.total - notes.data.items.length} older not shown.</p>
          )}
        </>
      )}
      <QuickNoteDialog isOpen={adding} onOpenChange={setAdding} link={link} />
    </>
  )
}
