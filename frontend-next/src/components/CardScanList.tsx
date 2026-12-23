import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import type { Api } from '../api/client'
import type { CardScanListItem } from '../api/types'
import { cardScansQuery, discardScan, scanCard } from '../businessCards'
import type { CardFiles, SentPhotos } from '../cardUploads'
import { formatTimeAgo } from '../format'
import { Button } from './ui/Button'


type Props = {
  api: Api
  // The photos this tab still holds for a scan, for "Try again".
  photos: (id: string) => CardFiles | null
  onReview: (id: string) => void
  onDiscarded: (id: string) => void
  // The same photos, sent again, now under a new scan.
  onRetried: (from: string, to: string, sent: SentPhotos) => void
}

// The scans not yet imported or discarded (#287), hidden when there are none.
export function CardScanList({ api, ...actions }: Props) {
  const scans = useQuery(cardScansQuery(api))
  if (!scans.data?.length && !scans.error) return null

  return (
    <section className="panel card-scans" aria-labelledby="scans-heading">
      <div className="panel-header">
        <h2 id="scans-heading">Scans</h2>
      </div>
      <div className="panel-body">
        {scans.error && (
          <p className="form-error" role="alert">
            {scans.error.message}
          </p>
        )}
        <ul className="rows">
          {scans.data?.map((scan) => (
            <Scan key={scan.id} api={api} scan={scan} {...actions} />
          ))}
        </ul>
      </div>
    </section>
  )
}

function Scan({ api, scan, photos, onReview, onDiscarded, onRetried }: Props & { scan: CardScanListItem }) {
  const queryClient = useQueryClient()
  const refresh = () => queryClient.invalidateQueries({ queryKey: cardScansQuery(api).queryKey })
  const held = photos(scan.id)

  const discard = useMutation({
    mutationFn: () => discardScan(api, scan.id),
    onSuccess: () => onDiscarded(scan.id),
    onSettled: refresh,
  })
  // The server dropped the photos with the failure, so a retry uploads them
  // again and then clears the failed scan away.
  const retry = useMutation({
    mutationFn: async ({ front, back }: CardFiles) => {
      const { scan: created, sent } = await scanCard(api, front, back)
      onRetried(scan.id, created.id, sent)
      await discardScan(api, scan.id)
    },
    onSettled: refresh,
  })
  const busy = discard.isPending || retry.isPending
  const error = retry.error ?? discard.error

  return (
    <li>
      <div>
        {scan.status === 'ready' && (
          <strong>{[scan.contact_name, scan.organization_name].filter(Boolean).join(' · ')}</strong>
        )}
        {(scan.status === 'pending' || scan.status === 'reading') && <span role="status">Reading…</span>}
        {scan.status === 'failed' && (
          <>
            <p className="form-error">{scan.error}</p>
            {!held && <div className="small">Take a new photo of the card to try again.</div>}
          </>
        )}
        <div className="muted small">{formatTimeAgo(scan.created_at)}</div>
        {error && (
          <p className="form-error" role="alert">
            {error.message}
          </p>
        )}
      </div>
      {scan.status !== 'pending' && scan.status !== 'reading' && (
        <div className="card-side-actions">
          {scan.status === 'ready' && <Button onPress={() => onReview(scan.id)}>Review</Button>}
          {scan.status === 'failed' && held && (
            <Button onPress={() => retry.mutate(held)} isDisabled={busy}>
              {retry.isPending ? 'Uploading…' : 'Try again'}
            </Button>
          )}
          <Button variant="quiet" onPress={() => discard.mutate()} isDisabled={busy}>
            Discard
          </Button>
        </div>
      )}
    </li>
  )
}
