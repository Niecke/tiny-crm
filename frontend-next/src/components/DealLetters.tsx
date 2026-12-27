import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useNavigate } from '@tanstack/react-router'
import type { Api } from '../api/client'
import type { DealRead } from '../api/types'
import { formatDay, localDay } from '../format'
import { createLetter, dealLettersQuery, invalidateLetters, isSent, letterTitle } from '../letters'
import { Button } from './ui/Button'

// The deal page's "Letters" tab.
export function DealLetters({ api, deal }: { api: Api; deal: DealRead }) {
  const navigate = useNavigate()
  const letters = useQuery({ ...dealLettersQuery(api, deal.id), refetchOnMount: false })
  const queryClient = useQueryClient()
  const newLetter = useMutation({
    mutationFn: () => createLetter(api, deal.id),
    onSuccess: async (created) => {
      await invalidateLetters(queryClient)
      await navigate({ to: '/deals/$dealId/letters/$letterId', params: { dealId: deal.id, letterId: created.id } })
    },
  })

  return (
    <>
      {/* A letter needs a deal that is still being worked on; the API
          refuses the rest, so the button is not offered. */}
      {!deal.archived_at && deal.is_open && (
        <div className="tab-toolbar">
          <Button variant="quiet" onPress={() => newLetter.mutate()} isDisabled={newLetter.isPending}>
            {newLetter.isPending ? 'Creating…' : 'New letter'}
          </Button>
        </div>
      )}
      {newLetter.error && (
        <p className="form-error" role="alert">
          {newLetter.error.message}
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
