import { useQuery } from '@tanstack/react-query'
import { createFileRoute, Link } from '@tanstack/react-router'
import { useEffect, useState } from 'react'
import { ArchivedToggle } from '../../../components/Archive'
import { TagFilter } from '../../../components/TagFilter'
import { TaskList } from '../../../components/TaskList'
import { TaskNotices } from '../../../components/TaskNotices'
import { TaskSnooze } from '../../../components/TaskSnooze'
import { Checkbox } from '../../../components/ui/Checkbox'
import { Pagination } from '../../../components/ui/Pagination'
import { SearchField } from '../../../components/ui/SearchField'
import { Select } from '../../../components/ui/Select'
import { PAGE_SIZE } from '../../../contacts'
import { taskSortOptions, tasksQuery, useTaskActions } from '../../../tasks'
import { useDebounced } from '../../../useDebounced'

export const Route = createFileRoute('/_authed/tasks/')({
  component: TasksList,
})

function TasksList() {
  const { api } = Route.useRouteContext()
  const filters = Route.useSearch()
  const { q = '', done = false, tag: tags = [], sort, archived = false, page = 1 } = filters
  const navigate = Route.useNavigate()

  const [input, setInput] = useState(q)
  const search = useDebounced(input.trim())

  useEffect(() => {
    if (search !== q)
      void navigate({ search: (prev) => ({ ...prev, q: search || undefined, page: undefined }), replace: true })
  }, [search, q, navigate])

  const { data, error, isPending, isPlaceholderData } = useQuery(
    tasksQuery(api, { q: search, done, tags, sort, archived, page }),
  )
  const actions = useTaskActions(api)
  const [now] = useState(() => Date.now())

  return (
    <div className="page">
      <header className="page-header page-header-row">
        <div className="page-header">
          <h1>Tasks</h1>
          <p>
            {sort === 'priority'
              ? 'Most important first; soonest due among equals.'
              : 'Soonest due first; undated tasks at the end.'}
          </p>
        </div>
        <Link to="/tasks/new" search={filters} className="button">
          New task
        </Link>
      </header>

      <div className="toolbar filters">
        <SearchField label="Search tasks" placeholder="Search titles" value={input} onChange={setInput} />
        <Checkbox
          isSelected={done}
          onChange={(v) =>
            void navigate({ search: (prev) => ({ ...prev, done: v || undefined, page: undefined }), replace: true })
          }
        >
          Show done
        </Checkbox>
        <TagFilter
          archived={archived}
          value={tags}
          onChange={(v) =>
            void navigate({ search: (prev) => ({ ...prev, tag: v.length ? v : undefined, page: undefined }), replace: true })
          }
        />
        <Select
          label="Sort by"
          hideLabel
          options={taskSortOptions}
          value={sort ?? 'due_date'}
          onChange={(v) =>
            void navigate({
              search: (prev) => ({ ...prev, sort: v && v !== 'due_date' ? v : undefined, page: undefined }),
              replace: true,
            })
          }
        />
        <ArchivedToggle
          isSelected={archived}
          onChange={(v) =>
            void navigate({ search: (prev) => ({ ...prev, archived: v || undefined, tag: undefined, page: undefined }), replace: true })
          }
        />
      </div>

      <TaskNotices {...actions} />

      {isPending ? (
        <p className="muted">Loading…</p>
      ) : error ? (
        <p className="form-error">{error.message}</p>
      ) : data.items.length === 0 && page === 1 ? (
        <p className="muted">
          {search
            ? `No task matches “${search}”.`
            : tags.length
              ? 'No task matches these filters.'
            : archived
              ? 'Nothing archived.'
              : done
                ? 'No tasks yet.'
                : 'Nothing outstanding.'}
        </p>
      ) : (
        <>
          <div className="panel panel-body" data-stale={isPlaceholderData || undefined}>
            <TaskList
              tasks={data.items}
              onToggle={actions.done.toggle}
              pendingId={actions.done.pendingId}
              now={now}
              actions={(t) =>
                !t.done &&
                !t.archived_at && (
                  <TaskSnooze
                    title={t.title}
                    due={t.due_date}
                    isDisabled={actions.snooze.pendingId === t.id}
                    onSnooze={(day) => actions.snooze.snooze({ id: t.id, title: t.title, day })}
                  />
                )
              }
            />
          </div>
          <Pagination
            page={page}
            pageSize={PAGE_SIZE}
            total={data.total}
            isStale={isPlaceholderData}
            onChange={(next) => void navigate({ search: (prev) => ({ ...prev, page: next > 1 ? next : undefined }) })}
          />
        </>
      )}
    </div>
  )
}
