import { useQuery } from '@tanstack/react-query'
import { useRouteContext } from '@tanstack/react-router'
import { useState } from 'react'
import { PAGE_SIZE } from '../../contacts'
import { formatDay, localDay } from '../../format'
import { sequenceNotice } from '../../sequences'
import { organizationTasksQuery, type useToggleDone } from '../../tasks'
import { TaskList } from '../TaskList'
import { Pagination } from '../ui/Pagination'

// The organization page's "Tasks" tab: what is still open, each row naming its
// contact and deal.
export function TasksPanel({
  organizationId,
  toggling,
  now,
}: {
  organizationId: string
  // Held by the page, so an error or a "Repeated" notice is still said after a
  // tab switch.
  toggling: ReturnType<typeof useToggleDone>
  now: number
}) {
  const { api } = useRouteContext({ from: '/_authed' })
  const [page, setPage] = useState(1)
  const tasks = useQuery({ ...organizationTasksQuery(api, organizationId, page), refetchOnMount: false })
  const { toggle, pendingId, error: toggleError, repeated, sequence } = toggling

  // Ticking off the last row of the last page leaves nothing to show on it. Not
  // while fetching: a cached empty page may have tasks again by now.
  if (page > 1 && !tasks.isFetching && tasks.data?.items.length === 0) setPage(page - 1)

  return (
    <>
      {repeated && (
        <p className="notice" role="status">
          Repeated: “{repeated.title}” is due again {formatDay(localDay(repeated.due))}.
        </p>
      )}
      {sequence && (
        <p className="notice" role="status">
          {sequenceNotice(sequence)}
        </p>
      )}
      {toggleError && (
        <p className="form-error" role="alert">
          Could not update the task: {toggleError.message}
        </p>
      )}
      {tasks.isPending ? (
        <p className="muted">Loading…</p>
      ) : tasks.error ? (
        <p className="form-error">{tasks.error.message}</p>
      ) : tasks.data.items.length === 0 && page === 1 ? (
        <p className="muted">Nothing outstanding.</p>
      ) : (
        <>
          <TaskList tasks={tasks.data.items} onToggle={toggle} pendingId={pendingId} now={now} />
          <Pagination
            page={page}
            pageSize={PAGE_SIZE}
            total={tasks.data.total}
            isStale={tasks.isPlaceholderData}
            onChange={setPage}
          />
        </>
      )}
    </>
  )
}
