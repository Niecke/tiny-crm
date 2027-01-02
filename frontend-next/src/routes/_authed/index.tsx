import { queryOptions, useQuery } from '@tanstack/react-query'
import { createFileRoute, Link } from '@tanstack/react-router'
import type { ReactNode } from 'react'
import { type Api, unwrap } from '../../api/client'
import type { BriefingInteraction, BriefingRead, BriefingTask } from '../../api/types'
import { briefingQuery, briefingTimezone } from '../../briefing'
import { InteractionCalendar, useCalendarView } from '../../components/InteractionCalendar'
import { NumbersSummary, WeeklyDealsPanel } from '../../components/NumbersSummary'
import { PriorityBadge } from '../../components/PriorityBadge'
import { TaskCheck } from '../../components/TaskList'
import { TaskNotices } from '../../components/TaskNotices'
import { TaskSnooze } from '../../components/TaskSnooze'
import { formatTime } from '../../format'
import { keepInTouchQuery } from '../../keepInTouch'
import { useTaskActions } from '../../tasks'
import { useMediaQuery } from '../../useMediaQuery'

const openDealsQuery = (api: Api) =>
  queryOptions({
    queryKey: ['count', 'deals', 'open'],
    queryFn: async () => (await unwrap(api.GET('/deals/', { params: { query: { limit: 1, status: 'open' } } }))).total,
  })

export const Route = createFileRoute('/_authed/')({
  component: Dashboard,
})

function Dashboard() {
  const { api } = Route.useRouteContext()
  const briefing = useQuery(briefingQuery(api))
  const actions = useTaskActions(api)
  const wide = useMediaQuery('(min-width: 768px)')

  const today = (
    <section className="panel" aria-label="Today">
      <div className="panel-body today-panel">
        {/* Outside TodayList: ticking the last task must not take Undo with it. */}
        <TaskNotices {...actions} />
        {briefing.isPending ? (
          <p className="muted">Loading…</p>
        ) : briefing.error ? (
          <p className="form-error">{briefing.error.message}</p>
        ) : (
          <TodayList briefing={briefing.data} actions={actions} />
        )}
      </div>
    </section>
  )
  const queues = <Queues briefing={briefing.data} />
  const timezone = briefingTimezone(briefing.data?.timezone)
  // Held here: crossing the breakpoint remounts the calendar.
  const calendarView = useCalendarView(timezone)
  const calendar = <InteractionCalendar timezone={timezone} view={calendarView} />

  return (
    <div className="page">
      <header className="page-header">
        <h1>Today</h1>
        {briefing.data && <p>{formatDay(briefing.data.date)}</p>}
      </header>

      {/* On a phone today's list comes before the figures. Not CSS `order`:
          keyboard and screen-reader order should match what is shown. */}
      {wide ? (
        <>
          <NumbersSummary />
          <WeeklyDealsPanel />

          <div className="dashboard">
            {today}
            <div className="dashboard-side">
              {queues}
              {calendar}
            </div>
          </div>
        </>
      ) : (
        <>
          {today}
          {queues}
          <NumbersSummary />
          <WeeklyDealsPanel />
          {calendar}
        </>
      )}
    </div>
  )
}

// Your own commitments for the day: tasks, what is planned, and the entries
// that were planned and never confirmed.
function TodayList({ briefing, actions }: { briefing: BriefingRead; actions: TaskActions }) {
  const { overdue_tasks, tasks_today, interactions_today, unconfirmed_interactions, timezone } = briefing
  const replied = briefing.sequences_replied ?? []
  const tasks = [...overdue_tasks, ...tasks_today]

  if (
    tasks.length === 0 &&
    interactions_today.length === 0 &&
    unconfirmed_interactions.length === 0 &&
    replied.length === 0
  ) {
    return <p className="today-clear">Nothing due today.</p>
  }

  return (
    <div className="today">
      {replied.length > 0 && (
        <Group
          title="Replied, sequence stopped"
          count={replied.length}
          note="They answered, so the sequence ended and its open task was put away. Reply to them yourself."
        >
          {replied.map((r) => (
            <li key={`${r.deal_id}-${r.ended_at}`}>
              <span className="row-main">
                <Link to="/deals/$dealId" params={{ dealId: r.deal_id }} className="row-link">
                  {r.deal_title}
                </Link>
                <span className="row-meta">
                  {[r.contact_name, r.organization_name, r.template_name].filter(Boolean).join(' · ')}
                </span>
              </span>
              <span className="row-side muted">{formatShortDate(r.ended_at, timezone)}</span>
            </li>
          ))}
        </Group>
      )}

      {tasks.length > 0 && (
        <Group title="Tasks" count={tasks.length}>
          {tasks.map((t) => (
            <TaskRow key={t.id} task={t} actions={actions} />
          ))}
        </Group>
      )}

      {interactions_today.length > 0 && (
        <Group title="Planned today" count={interactions_today.length}>
          {interactions_today.map((i) => (
            <InteractionRow key={i.id} interaction={i} when={formatTime(i.occurred_at, timezone)} />
          ))}
        </Group>
      )}

      {unconfirmed_interactions.length > 0 && (
        <Group
          title="Not confirmed"
          count={unconfirmed_interactions.length}
          note="Planned, the time has passed, never marked as happened. Until they are, the log is wrong."
        >
          {unconfirmed_interactions.map((i) => (
            <InteractionRow
              key={i.id}
              interaction={i}
              when={formatShortDate(i.occurred_at, timezone)}
              late={daysText(i.days_late, 'ago')}
            />
          ))}
        </Group>
      )}
    </div>
  )
}

function Group({ title, count, note, children }: { title: string; count: number; note?: string; children: ReactNode }) {
  return (
    <section className="today-group">
      <h2>
        {title} <span className="tab-count">{count}</span>
      </h2>
      {note && <p className="muted small">{note}</p>}
      <ul className="rows">{children}</ul>
    </section>
  )
}

type TaskActions = ReturnType<typeof useTaskActions>

function TaskRow({ task, actions: { done, snooze } }: { task: BriefingTask; actions: TaskActions }) {
  const step = task.sequence_step && task.sequence_step_count ? `step ${task.sequence_step} of ${task.sequence_step_count}` : null
  const about = [task.contact_name, task.deal_title, step, task.repeats && 'repeats'].filter(Boolean).join(' · ')
  return (
    <li className="task-row">
      <TaskCheck
        title={task.title}
        done={false}
        isDisabled={done.pendingId === task.id}
        onChange={() => done.toggle({ id: task.id, title: task.title, done: false })}
      />
      <span className="row-main">
        <span>
          <Link to="/tasks/$taskId" params={{ taskId: task.id }} className="row-link">
            {task.title}
          </Link>
          {task.priority > 0 && (
            <>
              {' '}
              <PriorityBadge priority={task.priority} />
            </>
          )}
        </span>
        {about && <span className="row-meta">{about}</span>}
      </span>
      {task.days_late > 0 ? (
        <span className="row-side late">{daysText(task.days_late, 'late')}</span>
      ) : (
        <span className="row-side muted">today</span>
      )}
      <TaskSnooze
        title={task.title}
        due={task.due_date}
        isDisabled={snooze.pendingId === task.id}
        onSnooze={(day) => snooze.snooze({ id: task.id, title: task.title, day })}
      />
    </li>
  )
}

function InteractionRow({
  interaction,
  when,
  late,
}: {
  interaction: BriefingInteraction
  when: string
  late?: string
}) {
  const meta = [
    when,
    interaction.kind,
    interaction.with_names.length > 0 && `with ${interaction.with_names.join(', ')}`,
    interaction.duration_minutes && `${interaction.duration_minutes} min`,
  ]
    .filter(Boolean)
    .join(' · ')
  return (
    <li>
      <span className="row-main">
        <Link to="/interactions/$interactionId" params={{ interactionId: interaction.id }} className="row-link">
          {interaction.subject}
        </Link>
        <span className="row-meta">{meta}</span>
      </span>
      {late && <span className="row-side late">{late}</span>}
    </li>
  )
}

// Queues worked elsewhere: counted here, not listed. Amber when something is
// waiting, grey when it is clear.
function Queues({ briefing }: { briefing: BriefingRead | undefined }) {
  const { api } = Route.useRouteContext()
  const openDeals = useQuery(openDealsQuery(api))
  // The list's own total, so this count and /keep-in-touch cannot disagree: the
  // briefing leaves out a contact whose only reason is a lost deal it lists.
  const keepInTouch = useQuery(keepInTouchQuery(api))

  const watches = briefing?.watches_due
  const neverSwept = watches?.filter((w) => w.never_swept).length

  return (
    <aside className="panel queues" aria-label="Waiting">
      <ul className="rows">
        <Queue
          label="Sources to sweep"
          count={watches?.length}
          hint={neverSwept ? `${neverSwept} never swept` : undefined}
          alert
        />
        <Queue label="Keep in touch" count={keepInTouch.data?.total} alert />
        {/* A reminder rather than a queue: listed only while something waits. */}
        {!!briefing?.retention_pending && (
          <Queue
            label={<Link to="/retention">Data retention</Link>}
            count={briefing.retention_pending}
            hint="marked for deletion, waiting for your approval"
            alert
          />
        )}
        <Queue label="Open deals" count={openDeals.data} />
      </ul>
    </aside>
  )
}

function Queue({ label, count, hint, alert }: { label: ReactNode; count: number | undefined; hint?: string; alert?: boolean }) {
  return (
    <li className="queue" data-tone={alert && count ? 'warning' : undefined}>
      <span className="row-main">
        <span>{label}</span>
        {hint && <span className="row-meta">{hint}</span>}
      </span>
      <span className="queue-count">{count ?? '–'}</span>
    </li>
  )
}

function daysText(days: number, suffix?: string): string {
  const text = days === 1 ? '1 day' : `${days} days`
  return suffix ? `${text} ${suffix}` : text
}

// The briefing's own date and timezone, so "today" and the times shown are
// the operator's — the same ones the Slack message printed.
function formatDay(isoDate: string): string {
  // Noon, so no timezone offset can move the date across midnight.
  return new Date(`${isoDate}T12:00:00`).toLocaleDateString(undefined, {
    weekday: 'long',
    day: 'numeric',
    month: 'long',
  })
}

const formatShortDate = (iso: string, timeZone: string) =>
  new Date(iso).toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'short', timeZone })
