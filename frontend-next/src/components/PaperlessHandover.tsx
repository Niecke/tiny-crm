import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import type { Api } from '../api/client'
import type { DocumentRead } from '../api/types'
import { documentQuery } from '../documents'
import { isSending, type PaperlessHandover as Handover, paperlessStatusQuery, sendToPaperless } from '../paperless'
import { Button } from './ui/Button'

// In the file panel of a document's page: send it to Paperless-ngx, and what
// became of that. Says nothing on an installation without Paperless, unless
// the document was sent there before.
export function PaperlessHandover({ api, doc }: { api: Api; doc: DocumentRead }) {
  const queryClient = useQueryClient()
  const status = useQuery(paperlessStatusQuery(api))
  const send = useMutation({
    mutationFn: () => sendToPaperless(api, doc.id),
    onSuccess: (saved) => queryClient.setQueryData(documentQuery(api, doc.id).queryKey, saved),
    // A 503 may have left a failed handover behind: show what is stored.
    onError: () => queryClient.invalidateQueries({ queryKey: documentQuery(api, doc.id).queryKey }),
  })

  const handover = doc.paperless
  const canSend = !!status.data?.configured && !doc.archived_at && (!handover || handover.status === 'failed')
  if (!handover && !canSend) return null

  const button = (label: string) => (
    <span>
      <Button variant="quiet" onPress={() => send.mutate()} isDisabled={send.isPending}>
        {send.isPending ? 'Sending…' : label}
      </Button>
    </span>
  )

  return (
    <div className="doc-paperless">
      {isSending(handover) && <span role="status">Sending to Paperless…</span>}
      {handover?.status === 'done' && <InPaperless handover={handover} />}
      {handover?.status === 'failed' && <p className="form-error">{handover.error}</p>}
      {canSend && button(handover ? 'Try again' : 'Send to Paperless')}
      {canSend && !handover && (
        <span className="row-meta">Paperless keeps its own copy and may have an AI service classify it.</span>
      )}
      {send.error && (
        <p className="form-error" role="alert">
          {send.error.message}
        </p>
      )}
    </div>
  )
}

function InPaperless({ handover }: { handover: Handover }) {
  return (
    <>
      <span>
        {handover.url ? (
          <a href={handover.url} target="_blank" rel="noreferrer">
            In Paperless
          </a>
        ) : (
          'In Paperless'
        )}{' '}
        <span className="row-meta">(VPN only)</span>
      </span>
      {handover.outdated && <span className="row-meta">The file was replaced since. Paperless has the older one.</span>}
    </>
  )
}

// In the confirmation of "Delete permanently": erasing here does not reach into
// Paperless. Any handover counts, a failed one too — the file may have arrived.
export function PaperlessEraseWarning({ handover }: { handover: DocumentRead['paperless'] }) {
  if (!handover) return null
  return (
    <>
      {' '}
      A copy may exist in Paperless. Delete it there too.
      {handover.url && (
        <>
          {' '}
          <a href={handover.url} target="_blank" rel="noreferrer">
            Open it in Paperless
          </a>
        </>
      )}
    </>
  )
}
