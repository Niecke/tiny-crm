import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { createFileRoute, Link } from '@tanstack/react-router'
import { useState } from 'react'
import { ApiError } from '../../../api/client'
import type { NoteRead, NoteUpdate } from '../../../api/types'
import { ArchiveButton, ArchivedNotice, ReadOnlyWhenArchived } from '../../../components/Archive'
import { ContactPicker, DealPicker, OrganizationPicker } from '../../../components/RecordPickers'
import { StaleSaveNotice } from '../../../components/StaleSaveNotice'
import { Button } from '../../../components/ui/Button'
import { TextField } from '../../../components/ui/TextField'
import { archiveNote, deleteNote, invalidateNotes, noteAddresses, noteLengthError, noteQuery, restoreNote, updateNote } from '../../../notes'
import { useArchive } from '../../../useArchive'
import { formError, useEditVersion } from '../../../useEditVersion'
import { useLeave } from '../../../useLeave'

// A note's page is its form: open it to read it, change it, or link it.
export const Route = createFileRoute('/_authed/notes/$noteId')({
  component: NotePage,
})

// One editor per note: going from one note to another keeps the route mounted,
// and the form's text and version must not follow along to the other note.
function NotePage() {
  const { noteId } = Route.useParams()
  return <EditNote key={noteId} noteId={noteId} />
}

function EditNote({ noteId }: { noteId: string }) {
  const { api } = Route.useRouteContext()
  const filters = Route.useSearch()
  const queryClient = useQueryClient()
  const note = useQuery(noteQuery(api, noteId))
  // The form keeps what is typed while the note refetches underneath it.
  const edit = useEditVersion(note)
  const leave = useLeave({ to: '/notes', search: filters })

  const save = useMutation({
    mutationFn: (body: NoteUpdate) => updateNote(api, noteId, body, edit.version),
    onSuccess: async (saved) => {
      queryClient.setQueryData(noteQuery(api, noteId).queryKey, saved)
      await invalidateNotes(queryClient)
      await leave()
    },
  })

  const archiving = useArchive({
    queryKey: noteQuery(api, noteId).queryKey,
    archive: () => archiveNote(api, noteId),
    // Archiving and restoring count the version up: start the form again, or
    // the next save would be refused as stale.
    restore: async () => {
      const restored = await restoreNote(api, noteId)
      await edit.reload()
      return restored
    },
    remove: () => deleteNote(api, noteId),
    leave,
  })

  return (
    <div className="page page-narrow">
      <Link to="/notes" search={filters} className="back-link">
        ← Notes
      </Link>
      <header className="page-header">
        <h1>Note</h1>
      </header>
      <StaleSaveNotice error={save.error} onReload={() => void edit.reload().then(() => save.reset())} />
      {note.data && <ArchivedNotice record={note.data} noun="note" name={note.data.title} archiving={archiving} />}

      {note.isPending ? (
        <p className="muted">Loading…</p>
      ) : note.error ? (
        <p className="form-error">
          {note.error instanceof ApiError && note.error.status === 404
            ? 'This note does not exist, or was deleted.'
            : note.error.message}
        </p>
      ) : (
        <ReadOnlyWhenArchived record={note.data}>
          <NoteForm
            key={edit.formKey}
            initial={note.data}
            onSubmit={(body) => save.mutate(body)}
            pending={save.isPending}
            error={formError(save.error)}
            onCancel={() => void leave()}
            extraActions={!note.data.archived_at && <ArchiveButton archiving={archiving} />}
          />
        </ReadOnlyWhenArchived>
      )}
    </div>
  )
}

function NoteForm({
  initial,
  onSubmit,
  pending,
  error,
  onCancel,
  extraActions,
}: {
  initial: NoteRead
  onSubmit: (body: NoteUpdate) => void
  pending: boolean
  error: Error | null
  onCancel: () => void
  extraActions: React.ReactNode
}) {
  const [body, setBody] = useState(initial.body)
  const [contactId, setContactId] = useState(initial.contact_id ?? null)
  const [organizationId, setOrganizationId] = useState(initial.organization_id ?? null)
  const [dealId, setDealId] = useState(initial.deal_id ?? null)
  const addresses = noteAddresses(body)
  // Only an edited text is sent, so only an edited one can be too long.
  const bodyError = !body.trim()
    ? 'A note needs some text.'
    : body === initial.body
      ? undefined
      : noteLengthError(body)

  return (
    <form
      className="panel form"
      onSubmit={(e) => {
        e.preventDefault()
        if (bodyError) return
        onSubmit({
          // Only when edited: a note carried over from the Inbox can be longer
          // than a save accepts, and must still take a link.
          body: body === initial.body ? undefined : body,
          contact_id: contactId,
          organization_id: organizationId,
          deal_id: dealId,
        })
      }}
    >
      <TextField
        label="Note"
        rows={10}
        value={body}
        onChange={setBody}
        isInvalid={Boolean(bodyError)}
        errorMessage={bodyError}
      />
      {addresses.length > 0 && (
        <ul className="note-links" aria-label="Links in this note">
          {addresses.map((url) => (
            <li key={url}>
              <a href={url} target="_blank" rel="noreferrer">
                {url}
              </a>
            </li>
          ))}
        </ul>
      )}

      <fieldset className="form-section">
        <legend>About</legend>
        <div className="form-row">
          <ContactPicker value={contactId} onChange={setContactId} initialLabel={initial.contact_name} />
          <OrganizationPicker
            value={organizationId}
            onChange={setOrganizationId}
            initialLabel={initial.organization_name}
          />
          <DealPicker value={dealId} onChange={setDealId} initialLabel={initial.deal_title} />
        </div>
      </fieldset>

      {error && (
        <p className="form-error" role="alert">
          {error.message}
        </p>
      )}

      <div className="form-actions">
        {extraActions && <span className="form-actions-start">{extraActions}</span>}
        <Button variant="quiet" onPress={onCancel}>
          Cancel
        </Button>
        <Button type="submit" isDisabled={pending || Boolean(bodyError)}>
          {pending ? 'Saving…' : 'Save'}
        </Button>
      </div>
    </form>
  )
}
