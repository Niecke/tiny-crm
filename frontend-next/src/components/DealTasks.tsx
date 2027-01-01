import { useQuery } from '@tanstack/react-query'
import { Link } from '@tanstack/react-router'
import type { Api } from '../api/client'
import type { DealRead } from '../api/types'
import { formatDay, localDay } from '../format'
import { sequenceNotice } from '../sequences'
import { linkedTasksQuery, useToggleDone } from '../tasks'
import { TaskList } from './TaskList'
import { Checkbox } from './ui/Checkbox'

// The deal page's "Tasks" tab. "Show done" is the page's, so it survives a tab
// switch and the tab's count follows it.
export function DealTasks({
  api,
  dealId,
  deal,
  now,
  showDone,
  onShowDoneChange,
}: {
  api: Api
  dealId: string
  deal: DealRead
  now: number
  showDone: boolean
  onShowDoneChange: (showDone: boolean) => void
}) {
  const tasks = useQuery({ ...linkedTasksQuery(api, { deal_id: dealId }, showDone), refetchOnMount: false })
  const taskToggle = useToggleDone(api, deal.id)

  return (
    <>
      <div className="tab-toolbar">
        <Checkbox isSelected={showDone} onChange={onShowDoneChange}>
          Show done
        </Checkbox>
        <Link
          to="/tasks/new"
          search={{
            dealId: deal.id,
            dealTitle: deal.title,
            contactId: deal.contact_id ?? undefined,
            contactName: deal.contact_name ?? undefined,
          }}
          className="button button-quiet"
        >
          Add task
        </Link>
      </div>
      {taskToggle.repeated && (
        <p className="notice" role="status">
          Repeated: “{taskToggle.repeated.title}” is due again {formatDay(localDay(taskToggle.repeated.due))}.
        </p>
      )}
      {taskToggle.sequence && (
        <p className="notice" role="status">
          {sequenceNotice(taskToggle.sequence)}
        </p>
      )}
      {tasks.isPending ? (
        <p className="muted">Loading…</p>
      ) : tasks.error ? (
        <p className="form-error">{tasks.error.message}</p>
      ) : tasks.data.items.length === 0 ? (
        <p className="muted">{showDone ? 'No tasks about this deal.' : 'Nothing outstanding.'}</p>
      ) : (
        <TaskList
          tasks={tasks.data.items}
          onToggle={taskToggle.toggle}
          pendingId={taskToggle.pendingId}
          hideAbout="deal"
          now={now}
        />
      )}
    </>
  )
}
