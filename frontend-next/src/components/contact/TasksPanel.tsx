import { useQuery } from '@tanstack/react-query'
import { Link, useRouteContext } from '@tanstack/react-router'
import type { ContactRead } from '../../api/types'
import { formatDay, localDay } from '../../format'
import { sequenceNotice } from '../../sequences'
import { linkedTasksQuery, type useToggleDone } from '../../tasks'
import { TaskList } from '../TaskList'
import { Checkbox } from '../ui/Checkbox'

export function TasksPanel({
  contact: c,
  showDone,
  onShowDoneChange,
  taskToggle,
  now,
}: {
  contact: ContactRead
  showDone: boolean
  onShowDoneChange: (showDone: boolean) => void
  taskToggle: ReturnType<typeof useToggleDone>
  now: number
}) {
  const { api } = useRouteContext({ from: '/_authed' })
  const tasks = useQuery(linkedTasksQuery(api, { contact_id: c.id }, showDone))
  const { toggle, pendingId, error: toggleError, repeated, sequence } = taskToggle

  return (
    <>
      <div className="tab-toolbar">
        <Checkbox isSelected={showDone} onChange={onShowDoneChange}>
          Show done
        </Checkbox>
        <Link
          to="/tasks/new"
          search={{ contactId: c.id, contactName: c.name }}
          className="button button-quiet"
        >
          Add task
        </Link>
      </div>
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
      ) : tasks.data.items.length === 0 ? (
        <p className="muted">{showDone ? 'No tasks about this contact.' : 'Nothing outstanding.'}</p>
      ) : (
        <TaskList tasks={tasks.data.items} onToggle={toggle} pendingId={pendingId} hideAbout="contact" now={now} />
      )}
    </>
  )
}
