import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Link, useRouteContext } from '@tanstack/react-router'
import { useState } from 'react'
import type { NoteRead } from '../api/types'
import { archiveNote, createNote, deleteNote, invalidateNotes, noteLengthError } from '../notes'
import { Button } from './ui/Button'
import { Modal } from './ui/Modal'
import { TextField, type TextFieldProps } from './ui/TextField'

// What a note opened from a record page is filed under.
export type NoteLink = {
  contact?: { id: string; name: string }
  organization?: { id: string; name: string }
  deal?: { id: string; title: string }
}

// The always-there way to write something down.
// `className` picks the look: quick-note-sidebar or quick-note-fab. The shell
// renders both and styles.css shows one per screen size.
export function QuickNoteButton({ className }: { className?: string }) {
  const [isOpen, setOpen] = useState(false)
  return (
    <>
      <Button className={`quick-note ${className ?? ''}`} onPress={() => setOpen(true)} aria-label="Quick note">
        <span aria-hidden="true">+</span>
        <span className="quick-note-label">Quick note</span>
      </Button>
      <QuickNoteDialog isOpen={isOpen} onOpenChange={setOpen} />
    </>
  )
}

// Stays open after a save, with the field cleared and focused, for the next one.
export function QuickNoteDialog({
  isOpen,
  onOpenChange,
  link,
}: {
  isOpen: boolean
  onOpenChange: (isOpen: boolean) => void
  link?: NoteLink
}) {
  const { api } = useRouteContext({ from: '/_authed' })
  const queryClient = useQueryClient()
  const [body, setBody] = useState('')
  // Saved in this sitting, newest first: what Undo and Open point at, and the
  // count.
  const [saved, setSaved] = useState<NoteRead[]>([])
  // Bumped after each save to remount the field, which puts the focus back.
  const [round, setRound] = useState(0)

  const save = useMutation({
    mutationFn: () =>
      createNote(api, {
        body: body.trim(),
        contact_id: link?.contact?.id,
        organization_id: link?.organization?.id,
        deal_id: link?.deal?.id,
      }),
    onSuccess: (note) => {
      setSaved((prev) => [note, ...prev])
      setBody('')
      setRound((n) => n + 1)
      // Not awaited: the field stays read-only until the save counts as done,
      // and the next note must not wait for the lists to reload.
      void invalidateNotes(queryClient)
    },
  })

  // Delete is only for an archived note, so undoing takes both steps.
  const undo = useMutation({
    mutationFn: async (id: string) => {
      await archiveNote(api, id)
      await deleteNote(api, id)
    },
    onSuccess: async (_, id) => {
      setSaved((prev) => prev.filter((n) => n.id !== id))
      await invalidateNotes(queryClient)
    },
  })

  function close(open: boolean) {
    onOpenChange(open)
    if (!open) {
      setSaved([])
      // A save still running keeps the field read-only if reopened.
      if (!save.isPending) save.reset()
      undo.reset()
    }
  }

  const tooLong = noteLengthError(body)

  // Empty does nothing: it is a double tap, not an error.
  function submit() {
    if (body.trim() && !tooLong && !save.isPending) save.mutate()
  }

  // Enter is a new line; with Ctrl or ⌘ it saves.
  // React Aria stops a handled key here, so every other one is passed on, or
  // Escape would not close the dialog.
  function onKeyDown(e: Parameters<NonNullable<TextFieldProps['onKeyDown']>>[0]) {
    if (e.key !== 'Enter' || !(e.ctrlKey || e.metaKey)) {
      e.continuePropagation()
      return
    }
    e.preventDefault()
    submit()
  }

  const linkedTo = [link?.deal?.title, link?.contact?.name, link?.organization?.name].filter(Boolean).join(', ')
  const last = saved[0]

  return (
    <Modal title="Quick note" isOpen={isOpen} onOpenChange={close}>
      <form
        className="quick-form"
        onSubmit={(e) => {
          e.preventDefault()
          submit()
        }}
      >
        {linkedTo && (
          <p className="muted small">
            Linked to <strong>{linkedTo}</strong>
          </p>
        )}
        {/* Read-only while saving: the field is cleared when the answer arrives. */}
        <TextField
          key={round}
          label="Note"
          rows={5}
          value={body}
          onChange={setBody}
          onKeyDown={onKeyDown}
          isReadOnly={save.isPending}
          autoFocus
          isInvalid={Boolean(tooLong)}
          errorMessage={tooLong}
        />

        {(save.error ?? undo.error) && (
          <p className="form-error" role="alert">
            {(save.error ?? undo.error)?.message}
          </p>
        )}

        {last && (
          <div className="quick-saved" aria-live="polite">
            <p className="muted small note-title">
              {saved.length} saved — last: <strong>{last.title}</strong>
            </p>
            <span className="quick-saved-actions">
              <Button variant="quiet" className="link-button" onPress={() => undo.mutate(last.id)} isDisabled={undo.isPending}>
                Undo
              </Button>
              <Link to="/notes/$noteId" params={{ noteId: last.id }} className="button button-quiet link-button" onClick={() => close(false)}>
                Open
              </Link>
            </span>
          </div>
        )}

        <div className="form-actions">
          <Button variant="quiet" onPress={() => close(false)}>
            Done
          </Button>
          <Button type="submit" isDisabled={!body.trim() || Boolean(tooLong) || save.isPending}>
            {save.isPending ? 'Saving…' : 'Save'}
          </Button>
        </div>
      </form>
    </Modal>
  )
}
