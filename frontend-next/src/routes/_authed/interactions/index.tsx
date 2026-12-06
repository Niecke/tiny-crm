import { useQuery } from '@tanstack/react-query'
import { createFileRoute, Link } from '@tanstack/react-router'
import { useEffect, useState } from 'react'
import { briefingQuery, briefingTimezone } from '../../../briefing'
import { InteractionCalendar } from '../../../components/InteractionCalendar'
import { InteractionList } from '../../../components/InteractionList'
import { InteractionWeek } from '../../../components/InteractionWeek'
import { TagFilter } from '../../../components/TagFilter'
import { Pagination } from '../../../components/ui/Pagination'
import { ArchivedToggle } from '../../../components/Archive'
import { Checkbox } from '../../../components/ui/Checkbox'
import { SearchField } from '../../../components/ui/SearchField'
import { Segmented } from '../../../components/ui/Segmented'
import { Select } from '../../../components/ui/Select'
import { PAGE_SIZE } from '../../../contacts'
import { directionOptions, interactionsQuery, kindOptions, useToggleHappened } from '../../../interactions'
import { useDebounced } from '../../../useDebounced'

export const Route = createFileRoute('/_authed/interactions/')({
  component: Activity,
})

const viewOptions = [
  { value: 'list', label: 'List' },
  { value: 'calendar', label: 'Calendar' },
] as const
const spanOptions = [
  { value: 'month', label: 'Month' },
  { value: 'week', label: 'Week' },
] as const

// Two lists from one search: what is planned (soonest first) and what has
// been logged (newest first). Side by side on a desktop, stacked on a phone
// with Planned on top, since it is the shorter and the one acted on.
// `?view=calendar` shows the same interactions by date instead (#132).
function Activity() {
  const filters = Route.useSearch()
  const navigate = Route.useNavigate()
  const view = filters.view ?? 'list'

  return (
    <div className="page">
      <header className="page-header page-header-row">
        <div className="page-header">
          <h1>Interactions</h1>
          <p>Calls, meetings, mails and notes — planned and logged.</p>
        </div>
        <div className="header-actions">
          <Segmented
            label="View"
            options={[...viewOptions]}
            value={view}
            onChange={(v) =>
              void navigate({
                search: (prev) => ({ ...prev, view: v === 'calendar' ? v : undefined, span: undefined }),
                replace: true,
              })
            }
          />
          <Link to="/interactions/new" search={filters} className="button">
            Log interaction
          </Link>
        </div>
      </header>
      {view === 'calendar' ? <CalendarView /> : <ListView />}
    </div>
  )
}

// By date, in the briefing's timezone like the dashboard's month grid. The
// list's filters do not apply here, so they are not shown.
function CalendarView() {
  const { api } = Route.useRouteContext()
  const { span } = Route.useSearch()
  const navigate = Route.useNavigate()
  const briefing = useQuery(briefingQuery(api))
  const timezone = briefingTimezone(briefing.data?.timezone)

  return (
    <>
      <div className="toolbar">
        <Segmented
          label="Span"
          options={[...spanOptions]}
          value={span ?? 'month'}
          onChange={(v) =>
            void navigate({ search: (prev) => ({ ...prev, span: v === 'week' ? v : undefined }), replace: true })
          }
        />
      </div>
      {span === 'week' ? (
        <InteractionWeek key={timezone} timezone={timezone} />
      ) : (
        <div className="interactions-month">
          <InteractionCalendar key={timezone} timezone={timezone} />
        </div>
      )}
    </>
  )
}

function ListView() {
  const { api } = Route.useRouteContext()
  const filters = Route.useSearch()
  const { q = '', kind, direction, tag: tags = [], archived = false, unlinked = false, planned = 1, page = 1 } = filters
  const navigate = Route.useNavigate()

  const [input, setInput] = useState(q)
  const search = useDebounced(input.trim())

  useEffect(() => {
    if (search !== q)
      void navigate({
        search: (prev) => ({ ...prev, q: search || undefined, planned: undefined, page: undefined }),
        replace: true,
      })
  }, [search, q, navigate])

  const upcoming = useQuery(interactionsQuery(api, true, { q: search, kind, direction, tags, archived, unlinked, page: planned }))
  const log = useQuery(interactionsQuery(api, false, { q: search, kind, direction, tags, archived, unlinked, page }))
  const { toggle, pendingId, error: toggleError } = useToggleHappened(api)
  const filtered = Boolean(search || kind || direction || unlinked || tags.length)
  const [now] = useState(() => Date.now())

  return (
    <>
      <div className="toolbar filters">
        <SearchField label="Search interactions" placeholder="Search subjects and notes" value={input} onChange={setInput} />
        <Select
          label="Kind"
          hideLabel
          emptyLabel="All kinds"
          options={kindOptions}
          value={kind ?? ''}
          onChange={(v) =>
            void navigate({
              search: (prev) => ({ ...prev, kind: v || undefined, planned: undefined, page: undefined }),
              replace: true,
            })
          }
        />
        <Select
          label="Direction"
          hideLabel
          emptyLabel="All directions"
          options={directionOptions}
          value={direction ?? ''}
          onChange={(v) =>
            void navigate({
              search: (prev) => ({ ...prev, direction: v || undefined, planned: undefined, page: undefined }),
              replace: true,
            })
          }
        />
        <TagFilter
          archived={archived}
          value={tags}
          onChange={(v) =>
            void navigate({
              search: (prev) => ({ ...prev, tag: v.length ? v : undefined, planned: undefined, page: undefined }),
              replace: true,
            })
          }
        />
        <ArchivedToggle
          isSelected={archived}
          onChange={(v) =>
            void navigate({ search: (prev) => ({ ...prev, archived: v || undefined, tag: undefined, planned: undefined, page: undefined }), replace: true })
          }
        />
        {/* Interactions about no contact, organization, deal or project show up on no record page (#417). */}
        <Checkbox
          isSelected={unlinked}
          onChange={(v) =>
            void navigate({ search: (prev) => ({ ...prev, unlinked: v || undefined, planned: undefined, page: undefined }), replace: true })
          }
        >
          Unlinked
        </Checkbox>
      </div>

      {toggleError && (
        <p className="form-error" role="alert">
          Could not update the interaction: {toggleError.message}
        </p>
      )}

      <div className="activity-grid">
        <section className="panel" aria-labelledby="planned-heading">
          <div className="panel-header">
            <h2 id="planned-heading">
              Planned {upcoming.data && <span className="tab-count">{upcoming.data.total}</span>}
            </h2>
          </div>
          <div className="panel-body" data-stale={upcoming.isPlaceholderData || undefined}>
            {upcoming.isPending ? (
              <p className="muted">Loading…</p>
            ) : upcoming.error ? (
              <p className="form-error">{upcoming.error.message}</p>
            ) : upcoming.data.items.length === 0 && planned === 1 ? (
              <p className="muted">{filtered ? 'Nothing planned matches.' : 'Nothing planned.'}</p>
            ) : (
              <>
                <InteractionList items={upcoming.data.items} onToggle={toggle} pendingId={pendingId} now={now} compact />
                <Pagination
                  page={planned}
                  pageSize={PAGE_SIZE}
                  total={upcoming.data.total}
                  isStale={upcoming.isPlaceholderData}
                  onChange={(next) =>
                    void navigate({ search: (prev) => ({ ...prev, planned: next > 1 ? next : undefined }) })
                  }
                />
              </>
            )}
          </div>
        </section>

        <section className="panel" aria-labelledby="log-heading">
          <div className="panel-header">
            <h2 id="log-heading">
              Activity log {log.data && <span className="tab-count">{log.data.total}</span>}
            </h2>
          </div>
          <div className="panel-body" data-stale={log.isPlaceholderData || undefined}>
            {log.isPending ? (
              <p className="muted">Loading…</p>
            ) : log.error ? (
              <p className="form-error">{log.error.message}</p>
            ) : log.data.items.length === 0 && page === 1 ? (
              <p className="muted">{filtered ? 'Nothing logged matches.' : 'No interactions logged yet.'}</p>
            ) : (
              <>
                <InteractionList items={log.data.items} onToggle={toggle} pendingId={pendingId} now={now} />
                <Pagination
                  page={page}
                  pageSize={PAGE_SIZE}
                  total={log.data.total}
                  isStale={log.isPlaceholderData}
                  onChange={(next) =>
                    void navigate({ search: (prev) => ({ ...prev, page: next > 1 ? next : undefined }) })
                  }
                />
              </>
            )}
          </div>
        </section>
      </div>
    </>
  )
}
