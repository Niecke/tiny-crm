import { useQuery } from '@tanstack/react-query'
import { createFileRoute, Link, useNavigate } from '@tanstack/react-router'
import { useState } from 'react'
import { z } from 'zod'
import { ApiError } from '../../../../api/client'
import { ArchivedNotice } from '../../../../components/Archive'
import { DealFacts, TenderFacts } from '../../../../components/DealFacts'
import { DealHeader } from '../../../../components/DealHeader'
import { DealSequencePanel } from '../../../../components/DealSequencePanel'
import { DealTabs } from '../../../../components/DealTabs'
import { LostReasonDialog } from '../../../../components/LostReasonDialog'
import { Notes, ProfileMain } from '../../../../components/RecordPage'
import { WonDialog } from '../../../../components/WonDialog'
import { archiveDeal, dealQuery, deleteDeal, restoreDeal } from '../../../../deals'
import { formatDate } from '../../../../format'
import { useArchive } from '../../../../useArchive'
import { dealTabs, useDealTabCounts } from '../../../../useDealTabCounts'
import { useMoveDeal } from '../../../../useMoveDeal'

const searchSchema = z.object({
  tab: z.enum(dealTabs).optional().catch(undefined),
})

export const Route = createFileRoute('/_authed/deals/$dealId/')({
  validateSearch: searchSchema,
  component: DealDetail,
})

function DealDetail() {
  const { api } = Route.useRouteContext()
  const { dealId } = Route.useParams()
  const { tab = 'tasks', ...filters } = Route.useSearch()
  const navigate = useNavigate()
  const deal = useQuery(dealQuery(api, dealId))
  const [showDone, setShowDone] = useState(false)
  const counts = useDealTabCounts(api, dealId, showDone)
  const mover = useMoveDeal(api, dealId)
  const [now] = useState(() => Date.now())

  const archiving = useArchive({
    queryKey: dealQuery(api, dealId).queryKey,
    archive: () => archiveDeal(api, dealId),
    restore: () => restoreDeal(api, dealId),
    remove: () => deleteDeal(api, dealId),
    leave: () => navigate({ to: '/deals', search: filters, replace: true }),
  })

  const back = (
    <Link to="/deals" search={filters} className="back-link">
      ← Deals
    </Link>
  )

  if (deal.isPending || deal.error) {
    return (
      <div className="page">
        {back}
        {deal.isPending ? (
          <p className="muted">Loading…</p>
        ) : (
          <p className="form-error">
            {deal.error instanceof ApiError && deal.error.status === 404
              ? 'This deal does not exist, or was deleted.'
              : deal.error.message}
          </p>
        )}
      </div>
    )
  }

  const d = deal.data

  return (
    <div className="page page-record">
      {back}

      <ArchivedNotice record={d} noun="deal" name={d.title} archiving={archiving}>
        Its stage history and its letters go with it; its tasks, interactions and documents are kept.
      </ArchivedNotice>

      <DealHeader deal={d} filters={filters} archiving={archiving} />

      {d.anonymized_at && (
        <p className="notice">Personal data was removed on {formatDate(d.anonymized_at)}.</p>
      )}

      {mover.error && (
        <p className="form-error" role="alert">
          Could not move the deal: {mover.error.message}
        </p>
      )}

      <div className="profile">
        <ProfileMain>
          <DealFacts deal={d} onMove={(stage) => mover.move(d, stage)} moving={mover.pendingId === d.id} />
          {!d.anonymized_at && <DealSequencePanel api={api} deal={d} now={now} />}
          {d.deal_kind === 'tender' && <TenderFacts deal={d} now={now} />}
          {d.notes && <Notes>{d.notes}</Notes>}
        </ProfileMain>

        <DealTabs
          api={api}
          dealId={dealId}
          deal={d}
          now={now}
          tab={tab}
          onTabChange={(next) =>
            void navigate({
              to: '.',
              search: { ...filters, tab: next === 'tasks' ? undefined : next },
              replace: true,
            })
          }
          counts={counts}
          showDone={showDone}
          onShowDoneChange={setShowDone}
        />
      </div>

      <LostReasonDialog api={api} deal={mover.askingWhy} onConfirm={mover.confirmLost} onCancel={mover.cancelLost} />
      <WonDialog asking={mover.askingWon} onConfirm={mover.confirmWon} onCancel={mover.cancelWon} />
    </div>
  )
}
