import { useQuery } from '@tanstack/react-query'
import { createFileRoute } from '@tanstack/react-router'
import { useEffect, useState } from 'react'
import { ArchivedToggle } from '../../../components/Archive'
import { NoteRows } from '../../../components/NoteRows'
import { QuickNoteDialog } from '../../../components/QuickNote'
import { Button } from '../../../components/ui/Button'
import { Checkbox } from '../../../components/ui/Checkbox'
import { Pagination } from '../../../components/ui/Pagination'
import { SearchField } from '../../../components/ui/SearchField'
import { PAGE_SIZE } from '../../../contacts'
import { notesQuery } from '../../../notes'
import { useDebounced } from '../../../useDebounced'

export const Route = createFileRoute('/_authed/notes/')({
  component: NotesList,
})

function NotesList() {
  const { api } = Route.useRouteContext()
  const filters = Route.useSearch()
  const { q = '', unlinked = false, archived = false, page = 1 } = filters
  const navigate = Route.useNavigate()
  const [adding, setAdding] = useState(false)

  const [input, setInput] = useState(q)
  const search = useDebounced(input.trim())

  // Back and forward change `q` while the page stays open; the field follows.
  // A `q` the field sent itself equals its debounced text and is left alone, or
  // a keystroke typed meanwhile would be lost.
  const [seenQ, setSeenQ] = useState(q)
  if (q !== seenQ) {
    setSeenQ(q)
    if (q !== search) setInput(q)
  }

  // Only once the debounce has caught up with the field: until then `search` is
  // the text from before the address changed, and sending it would undo that.
  useEffect(() => {
    if (search !== q && search === input.trim())
      void navigate({ search: (prev) => ({ ...prev, q: search || undefined, page: undefined }), replace: true })
  }, [search, input, q, navigate])

  const { data, error, isPending, isPlaceholderData } = useQuery(
    notesQuery(api, { q, unlinked, archived, page }),
  )

  return (
    <div className="page">
      <header className="page-header page-header-row">
        <div className="page-header">
          <h1>Notes</h1>
          <p>Newest first.</p>
        </div>
        <Button onPress={() => setAdding(true)}>New note</Button>
      </header>

      <div className="toolbar filters">
        <SearchField label="Search notes" placeholder="Search" value={input} onChange={setInput} />
        <Checkbox
          isSelected={unlinked}
          onChange={(v) =>
            void navigate({ search: (prev) => ({ ...prev, unlinked: v || undefined, page: undefined }), replace: true })
          }
        >
          Not linked
        </Checkbox>
        <ArchivedToggle
          isSelected={archived}
          onChange={(v) =>
            void navigate({ search: (prev) => ({ ...prev, archived: v || undefined, page: undefined }), replace: true })
          }
        />
      </div>

      {isPending ? (
        <p className="muted">Loading…</p>
      ) : error ? (
        <p className="form-error">{error.message}</p>
      ) : data.items.length === 0 && page === 1 ? (
        <p className="muted">
          {q
            ? `No note matches “${q}”.`
            : unlinked
              ? 'Every note is linked.'
              : archived
                ? 'Nothing archived.'
                : 'No notes yet.'}
        </p>
      ) : (
        <>
          <div className="panel panel-body" data-stale={isPlaceholderData || undefined}>
            <NoteRows notes={data.items} search={filters} />
          </div>
          <Pagination
            page={page}
            pageSize={PAGE_SIZE}
            total={data.total}
            isStale={isPlaceholderData}
            onChange={(next) => void navigate({ search: (prev) => ({ ...prev, page: next > 1 ? next : undefined }) })}
          />
        </>
      )}
      <QuickNoteDialog isOpen={adding} onOpenChange={setAdding} />
    </div>
  )
}
