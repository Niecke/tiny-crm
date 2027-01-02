import { useQuery } from '@tanstack/react-query'
import { useRouteContext } from '@tanstack/react-router'
import { useState } from 'react'
import { PAGE_SIZE } from '../../contacts'
import { organizationDealsQuery } from '../../deals'
import { DealRows } from '../DealRows'
import { Pagination } from '../ui/Pagination'

// The organization page's "Deals" tab. The page loads the same query for the
// tab's count, so it is not fetched again when the tab opens.
export function DealsPanel({ organizationId }: { organizationId: string }) {
  const { api } = useRouteContext({ from: '/_authed' })
  const [page, setPage] = useState(1)
  const deals = useQuery({ ...organizationDealsQuery(api, organizationId, page), refetchOnMount: false })

  if (deals.isPending) return <p className="muted">Loading…</p>
  if (deals.error) return <p className="form-error">{deals.error.message}</p>
  if (deals.data.items.length === 0 && page === 1) return <p className="muted">No deals with this organization.</p>
  return (
    <>
      <DealRows deals={deals.data.items} showContact />
      <Pagination
        page={page}
        pageSize={PAGE_SIZE}
        total={deals.data.total}
        isStale={deals.isPlaceholderData}
        onChange={setPage}
      />
    </>
  )
}
