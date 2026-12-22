import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { createFileRoute, Link, useNavigate } from '@tanstack/react-router'
import { useState } from 'react'
import { ApiError } from '../../../../../api/client'
import type { LetterUpdate } from '../../../../../api/types'
import { LetterForm } from '../../../../../components/LetterForm'
import { SendLetterDialog } from '../../../../../components/SendLetterDialog'
import { StaleSaveNotice } from '../../../../../components/StaleSaveNotice'
import { Button } from '../../../../../components/ui/Button'
import { ConfirmDialog } from '../../../../../components/ui/ConfirmDialog'
import { invalidateDeals } from '../../../../../deals'
import {
  deleteLetter,
  downloadLetter,
  downloadLetterPdf,
  duplicateLetter,
  invalidateLetters,
  isSent,
  letterQuery,
  letterTitle,
  updateLetter,
} from '../../../../../letters'
import { formError, useEditVersion } from '../../../../../useEditVersion'

export const Route = createFileRoute('/_authed/deals/$dealId/letters/$letterId')({
  component: LetterPage,
})

// The router keeps this component mounted when only the param changes (after
// "Duplicate as new draft"); the key gives every letter its own edit version.
function LetterPage() {
  const { letterId } = Route.useParams()
  return <LetterPageInner key={letterId} />
}

function LetterPageInner() {
  const { api } = Route.useRouteContext()
  const { dealId, letterId } = Route.useParams()
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const letter = useQuery(letterQuery(api, letterId))
  const editing = useEditVersion(letter)
  const [dirty, setDirty] = useState(false)
  const [sending, setSending] = useState(false)
  const [confirmDelete, setConfirmDelete] = useState(false)

  const save = useMutation({
    mutationFn: (body: LetterUpdate) => updateLetter(api, letterId, body, editing.version),
    onSuccess: async (saved) => {
      queryClient.setQueryData(letterQuery(api, letterId).queryKey, saved)
      await invalidateLetters(queryClient)
      // The next save has to send the version this one produced.
      await editing.reload()
    },
  })

  const duplicate = useMutation({
    mutationFn: () => duplicateLetter(api, letterId),
    onSuccess: async (copy) => {
      await invalidateLetters(queryClient)
      await navigate({ to: '/deals/$dealId/letters/$letterId', params: { dealId, letterId: copy.id } })
    },
  })

  const download = useMutation({ mutationFn: () => downloadLetter(api, letterId) })

  const downloadPdf = useMutation({ mutationFn: () => downloadLetterPdf(api, letterId) })

  const remove = useMutation({
    mutationFn: () => deleteLetter(api, letterId),
    onSuccess: async () => {
      queryClient.removeQueries({ queryKey: letterQuery(api, letterId).queryKey })
      await invalidateLetters(queryClient)
      await invalidateDeals(queryClient)
      await navigate({ to: '/deals/$dealId', params: { dealId }, search: { tab: 'letters' }, replace: true })
    },
  })

  const back = (
    <Link to="/deals/$dealId" params={{ dealId }} search={{ tab: 'letters' }} className="back-link">
      ← {letter.data?.deal_title ?? 'Deal'}
    </Link>
  )

  if (letter.isPending || letter.error) {
    return (
      <div className="page page-narrow">
        {back}
        {letter.isPending ? (
          <p className="muted">Loading…</p>
        ) : (
          <p className="form-error">
            {letter.error instanceof ApiError && letter.error.status === 404
              ? 'This letter does not exist, or was deleted.'
              : letter.error.message}
          </p>
        )}
      </div>
    )
  }

  const l = letter.data
  const sent = isSent(l)
  // Acting on a letter that differs from what is saved would act on the
  // wrong text: save first.
  const busy = dirty && !sent
  const actionError = duplicate.error ?? downloadPdf.error ?? download.error ?? remove.error

  return (
    <div className="page page-narrow">
      {back}
      <header className="page-header page-header-row">
        <div className="page-header">
          <h1>{letterTitle(l)}</h1>
          <p>
            <span className="badge" data-tone={sent ? 'success' : undefined}>
              {sent ? 'Sent' : 'Draft'}
            </span>
            {l.interaction_id && (
              <>
                {' '}
                <Link to="/interactions/$interactionId" params={{ interactionId: l.interaction_id }}>
                  Logged interaction
                </Link>
              </>
            )}
          </p>
        </div>
        <div className="header-actions">
          {!sent && (
            <Button onPress={() => setSending(true)} isDisabled={busy}>
              Mark as sent
            </Button>
          )}
          <Button variant="quiet" onPress={() => duplicate.mutate()} isDisabled={busy || duplicate.isPending}>
            Duplicate as new draft
          </Button>
          <Button onPress={() => downloadPdf.mutate()} isDisabled={busy || downloadPdf.isPending}>
            {downloadPdf.isPending ? 'Rendering…' : 'Download PDF'}
          </Button>
          <Button variant="quiet" onPress={() => download.mutate()} isDisabled={busy || download.isPending}>
            Download Markdown
          </Button>
          <Button variant="quiet" onPress={() => setConfirmDelete(true)}>
            Delete
          </Button>
        </div>
      </header>

      {busy && <p className="muted small">Save your changes first: the buttons above act on the saved letter.</p>}
      {actionError && (
        <p className="form-error" role="alert">
          {actionError.message}
        </p>
      )}
      <StaleSaveNotice error={save.error} onReload={() => void editing.reload().then(() => save.reset())} />

      <LetterForm
        key={editing.formKey}
        letter={l}
        onSubmit={(body) => save.mutate(body)}
        onDirtyChange={setDirty}
        pending={save.isPending}
        error={formError(save.error)}
      />

      <SendLetterDialog
        letter={l}
        version={editing.version}
        isOpen={sending}
        onOpenChange={setSending}
        onSent={(sentLetter) => {
          queryClient.setQueryData(letterQuery(api, letterId).queryKey, sentLetter)
          setSending(false)
          void editing.reload()
        }}
      />

      <ConfirmDialog
        title="Delete this letter?"
        isOpen={confirmDelete}
        onOpenChange={setConfirmDelete}
        onConfirm={() => remove.mutate()}
        confirmLabel="Delete"
        pendingLabel="Deleting…"
        pending={remove.isPending}
        error={remove.error}
      >
        <p>
          {sent
            ? 'This letter was sent. Deleting it loses the record of what was sent; the logged interaction stays.'
            : 'The draft is deleted for good.'}
        </p>
      </ConfirmDialog>
    </div>
  )
}
