import { queryOptions, useQuery } from '@tanstack/react-query'
import { type Api, unwrap } from '../api/client'
import { meQuery } from '../auth'
import { formatDateTime, formatTimeAgo } from '../format'

// Keys under 'system', so the System page's Recheck button asks these again.
const summaryQuery = (api: Api) =>
  queryOptions({
    queryKey: ['system', 'jobs', 'summary'],
    queryFn: () => unwrap(api.GET('/admin/jobs/summary')),
    retry: false,
    refetchInterval: 10_000,
  })

const failedQuery = (api: Api) =>
  queryOptions({
    queryKey: ['system', 'jobs', 'failed'],
    queryFn: () => unwrap(api.GET('/admin/jobs', { params: { query: { status: 'failed', limit: 50 } } })),
    retry: false,
    refetchInterval: 10_000,
  })

// A duration as the server measured it, so this browser's clock has no say.
function formatWait(seconds: number): string {
  if (seconds < 60) return `${seconds} s`
  if (seconds < 3_600) return `${Math.floor(seconds / 60)} min`
  if (seconds < 86_400) return `${Math.floor(seconds / 3_600)} h`
  return `${Math.floor(seconds / 86_400)} d`
}

// A worker is stale after 30 s, so "now" for anything under a minute would sit
// next to the badge: those count in seconds.
function formatSeen(iso: string, now: number): string {
  const seconds = Math.max(0, Math.floor((now - Date.parse(iso)) / 1000))
  return seconds < 60 ? `${seconds} s ago` : formatTimeAgo(iso, new Date(now))
}

// The background worker and its queues (#207). The endpoints are for
// superusers, so for anyone else there is no section and no request.
export function WorkerJobs({ api }: { api: Api }) {
  const me = useQuery(meQuery(api))
  return me.data?.is_superuser ? <Panel api={api} /> : null
}

function Panel({ api }: { api: Api }) {
  const summary = useQuery(summaryQuery(api))
  const failed = useQuery(failedQuery(api))
  const error = summary.error ?? failed.error

  return (
    <section className="panel" aria-labelledby="jobs-heading">
      <div className="panel-header">
        <h2 id="jobs-heading">Worker and jobs</h2>
      </div>
      <div className="panel-body jobs">
        {error && (
          <p className="small" role="alert">
            <span className="badge" data-tone="danger">
              Could not load
            </span>{' '}
            <span className="mono muted">{error.message}</span>
          </p>
        )}
        {summary.isPending && <p className="muted">Checking…</p>}
        {summary.data && (
          <>
            <Workers workers={summary.data.workers} asOf={summary.dataUpdatedAt} />
            <Queues queues={summary.data.queues} />
          </>
        )}
        {failed.data && <FailedJobs jobs={failed.data} />}
      </div>
    </section>
  )
}

type Summary = Awaited<ReturnType<NonNullable<ReturnType<typeof summaryQuery>['queryFn']>>>

// `asOf` is when the summary arrived. It moves with every poll, so the ages do
// too, even when a dead worker leaves the data itself unchanged.
function Workers({ workers, asOf }: { workers: Summary['workers']; asOf: number }) {
  return (
    <div>
      <h3>Workers</h3>
      {workers.every((worker) => worker.stale) && (
        <p>
          <span className="badge" data-tone="danger">
            No worker running
          </span>
        </p>
      )}
      <ul className="rows">
        {workers.map((worker) => (
          <li key={worker.id}>
            <span className="label">Worker {worker.id}</span>
            <span>
              <span title={formatDateTime(worker.last_heartbeat)}>
                last seen {formatSeen(worker.last_heartbeat, asOf)}
              </span>
              {worker.stale && (
                <>
                  {' '}
                  <span className="badge" data-tone="warning">
                    stale
                  </span>
                </>
              )}
            </span>
          </li>
        ))}
      </ul>
    </div>
  )
}

function Queues({ queues }: { queues: Summary['queues'] }) {
  return (
    <div>
      <h3>Queues</h3>
      {queues.length === 0 ? (
        <p className="muted">Nothing waiting or failed, and nothing succeeded in the last 24 hours.</p>
      ) : (
        <ul className="rows">
          {queues.map((queue) => (
            <li key={queue.queue}>
              <span className="mono">{queue.queue}</span>
              <span className="jobs-counts">
                <span>{queue.todo} todo</span>
                <span>{queue.doing} doing</span>
                <span className={queue.failed > 0 ? 'badge' : undefined} data-tone={queue.failed > 0 ? 'danger' : undefined}>
                  {queue.failed} failed
                </span>
                <span>{queue.succeeded} succeeded in 24 h</span>
                {queue.oldest_todo_age_seconds !== null && (
                  <span className="muted">oldest waiting: {formatWait(queue.oldest_todo_age_seconds)}</span>
                )}
              </span>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

type Jobs = Awaited<ReturnType<NonNullable<ReturnType<typeof failedQuery>['queryFn']>>>

function FailedJobs({ jobs }: { jobs: Jobs }) {
  return (
    <div>
      <h3 id="failed-jobs-heading">Failed jobs</h3>
      {jobs.length === 0 ? (
        <p className="muted">No failed jobs.</p>
      ) : (
        <table className="table jobs-table" aria-labelledby="failed-jobs-heading">
          <thead>
            <tr>
              <th className="col-num">Job</th>
              <th>Task</th>
              <th className="col-optional">Queue</th>
              <th className="col-num col-optional">Attempts</th>
              <th className="col-finished">Finished</th>
            </tr>
          </thead>
          <tbody>
            {jobs.map((job) => (
              <tr key={job.id}>
                <td className="col-num">{job.id}</td>
                <td className="mono">{job.task_name}</td>
                <td className="mono col-optional">{job.queue}</td>
                <td className="col-num col-optional">{job.attempts}</td>
                <td>
                  {job.finished_at ? (
                    <span title={formatDateTime(job.finished_at)}>{formatTimeAgo(job.finished_at)}</span>
                  ) : (
                    <span className="muted">—</span>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {/* The error itself is not stored with the job. */}
      <p className="muted small">The reason a job failed is in the worker's log.</p>
    </div>
  )
}
