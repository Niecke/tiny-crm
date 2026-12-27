import {
  useIsMutating,
  useMutation,
  useMutationState,
  useQuery,
  useQueryClient,
} from '@tanstack/react-query'
import { Link, useNavigate } from '@tanstack/react-router'
import { useState } from 'react'
import type { Api } from '../api/client'
import type { DealRead } from '../api/types'
import { formatDay, localDay } from '../format'
import { createLetter, dealLettersQuery, invalidateLetters, isSent, letterTitle } from '../letters'
import { Button } from './ui/Button'

// The deal page's "Letters" tab.
export function DealLetters({ api, dealId, deal }: { api: Api; dealId: string; deal: DealRead }) {
  const navigate = useNavigate()
  const letters = useQuery({ ...dealLettersQuery(api, dealId), refetchOnMount: false })
  const queryClient = useQueryClient()
  // The tab unmounts when another is chosen, so a create and its failure are
  // read from the mutation cache: the letter must not be asked for twice, and
  // whoever is back and waiting must hear that it was refused.
  const mutationKey = ['letters', 'create', deal.id]
  const creating = useIsMutating({ mutationKey }) > 0
  const newLetter = useMutation({
    mutationKey,
    mutationFn: () => createLetter(api, deal.id),
    onSuccess: async (created) => {
      await invalidateLetters(queryClient)
      await navigate({ to: '/deals/$dealId/letters/$letterId', params: { dealId: deal.id, letterId: created.id } })
    },
  })
  // What had already failed when the tab was opened is not shown again.
  const [oldErrors] = useState(() =>
    queryClient.getMutationCache().findAll({ mutationKey }).map((m) => m.state.error),
  )
  const latestError = useMutationState({
    filters: { mutationKey },
    select: (mutation) => mutation.state.error,
  }).at(-1)
  const createError = latestError && !oldErrors.includes(latestError) ? latestError : null

  return (
    <>
      {/* A letter needs a deal that is still being worked on; the API
          refuses the rest, so the button is not offered. */}
      {!deal.archived_at && deal.is_open && (
        <div className="tab-toolbar">
          <Button variant="quiet" onPress={() => newLetter.mutate()} isDisabled={creating}>
            {creating ? 'Creating…' : 'New letter'}
          </Button>
        </div>
      )}
      {createError && (
        <p className="form-error" role="alert">
          {createError.message}
        </p>
      )}
      {letters.isPending ? (
        <p className="muted">Loading…</p>
      ) : letters.error ? (
        <p className="form-error">{letters.error.message}</p>
      ) : letters.data.items.length === 0 ? (
        <p className="muted">No letters on this deal yet.</p>
      ) : (
        <ul className="rows">
          {letters.data.items.map((l) => (
            <li key={l.id}>
              <span className="row-main">
                <Link
                  to="/deals/$dealId/letters/$letterId"
                  params={{ dealId: deal.id, letterId: l.id }}
                  className="row-link cell-title"
                >
                  {letterTitle(l)}
                </Link>
                <span className="row-meta">
                  {l.sent_on
                    ? `Sent ${formatDay(l.sent_on)}`
                    : `Created ${formatDay(localDay(l.created_at))}`}
                  {l.recipient_company && ` · ${l.recipient_company}`}
                </span>
              </span>
              <span className="badge" data-tone={isSent(l) ? 'success' : undefined}>
                {isSent(l) ? 'Sent' : 'Draft'}
              </span>
            </li>
          ))}
        </ul>
      )}
    </>
  )
}
