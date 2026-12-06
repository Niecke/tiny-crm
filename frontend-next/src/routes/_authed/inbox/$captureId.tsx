import { useQuery } from '@tanstack/react-query'
import { createFileRoute, Link, useNavigate, useRouterState } from '@tanstack/react-router'
import { ApiError } from '../../../api/client'
import type { CaptureRead } from '../../../api/types'
import { archiveCapture, captureQuery, capturesQuery, deleteCapture, restoreCapture } from '../../../captures'
import { ArchiveButton, ArchivedNotice } from '../../../components/Archive'
import { TriageForm } from '../../../components/TriageForm'
import { useArchive } from '../../../useArchive'
import { daysSince, formatDate } from '../../../format'

export const Route = createFileRoute('/_authed/inbox/$captureId')({
  component: Triage,
})

// One capture, worked: who they are (a new contact or one you already have),
// optionally the lead it opens and the message you sent — one request, then
// on to the next. The same flow as the Flutter inbox.
function Triage() {
  const { api } = Route.useRouteContext()
  const { captureId } = Route.useParams()
  const search = Route.useSearch()
  const capture = useQuery(captureQuery(api, captureId))
  // The waiting list, oldest first, for "n of m" and for where to go next.
  const waiting = useQuery(capturesQuery(api, 'new', ''))
  const flash = useRouterState({ select: (s) => s.location.state.flash })
  const navigate = useNavigate()

  const archiving = useArchive({
    queryKey: captureQuery(api, captureId).queryKey,
    archive: () => archiveCapture(api, captureId),
    restore: () => restoreCapture(api, captureId),
    remove: () => deleteCapture(api, captureId),
    leave: () => navigate({ to: '/inbox', search, replace: true }),
  })

  const queue = waiting.data?.items ?? []
  const position = queue.findIndex((c) => c.id === captureId)
  // The one after this, or the first other one when this was the last.
  const next = queue[position + 1] ?? queue.find((c) => c.id !== captureId)

  // Where a worked capture leads: the next one waiting, or back to the inbox.
  const advance = (flash: string) =>
    next
      ? navigate({ to: '/inbox/$captureId', params: { captureId: next.id }, search, state: { flash } })
      : navigate({ to: '/inbox', search, state: { flash: `${flash} That was the last one.` } })

  return (
    <div className="page page-narrow">
      <Link to="/inbox" search={search} className="back-link">
        ← Inbox
      </Link>

      {flash && (
        <p className="notice" role="status">
          {flash}
        </p>
      )}

      {capture.isPending ? (
        <p className="muted">Loading…</p>
      ) : capture.error ? (
        <p className="form-error">
          {capture.error instanceof ApiError && capture.error.status === 404
            ? 'This capture does not exist, or was deleted.'
            : capture.error.message}
        </p>
      ) : (
        <>
          <ArchivedNotice
            record={capture.data}
            noun="capture"
            name={capture.data.name ?? capture.data.raw}
            archiving={archiving}
          >
            Whatever it was converted into is kept.
          </ArchivedNotice>
          <header className="page-header page-header-row">
            <div className="page-header">
              {position >= 0 && (
                <p className="small">
                  {position + 1} of {queue.length} waiting
                </p>
              )}
              <h1>{capture.data.name ?? capture.data.raw}</h1>
            </div>
            {!capture.data.archived_at && (
              <div className="header-actions">
                <ArchiveButton archiving={archiving} />
                {capture.data.status === 'new' && next && (
                  <Link
                    to="/inbox/$captureId"
                    params={{ captureId: next.id }}
                    search={search}
                    className="button button-quiet"
                  >
                    Skip
                  </Link>
                )}
              </div>
            )}
          </header>

          <Captured capture={capture.data} />

          {capture.data.status !== 'new' ? (
            <Worked capture={capture.data} />
          ) : capture.data.archived_at ? null : (
            // Keyed by id: moving to the next capture starts a fresh form with
            // that capture's defaults. An archived capture cannot be worked,
            // so it gets no form; the notice above says how to bring it back.
            <TriageForm key={capture.data.id} capture={capture.data} hasNext={!!next} advance={advance} />
          )}
        </>
      )}
    </div>
  )
}

// What was captured: the original text, the link to look at while deciding,
// and how long it has waited.
function Captured({ capture }: { capture: CaptureRead }) {
  const days = daysSince(capture.created_at)
  return (
    <section className="panel facts captured">
      <dl>
        {capture.name && capture.raw !== capture.name && (
          <div className="fact">
            <dt>Captured as</dt>
            <dd>{capture.raw}</dd>
          </div>
        )}
        {capture.url && (
          <div className="fact">
            <dt>Link</dt>
            <dd>
              {/* Only http(s) reaches here: the server extracts links with an
                  http(s) pattern, and a shared url is taken as given — so the
                  scheme is checked before it becomes an href. */}
              {/^https?:\/\//i.test(capture.url) ? (
                <a href={capture.url} target="_blank" rel="noreferrer">
                  {capture.url}
                </a>
              ) : (
                capture.url
              )}
            </dd>
          </div>
        )}
        {capture.note && (
          <div className="fact">
            <dt>Note</dt>
            <dd>{capture.note}</dd>
          </div>
        )}
        <div className="fact">
          <dt>Captured</dt>
          <dd>
            {formatDate(capture.created_at)}
            {days > 0 && <span className="muted"> · waiting {days === 1 ? '1 day' : `${days} days`}</span>}
          </dd>
        </div>
      </dl>
    </section>
  )
}

function Worked({ capture }: { capture: CaptureRead }) {
  return (
    <section className="panel facts">
      {capture.status === 'converted' ? (
        <p>
          Converted{capture.triaged_at && ` on ${formatDate(capture.triaged_at)}`} into{' '}
          <strong>{capture.contact_name ?? 'a contact'}</strong>
          {capture.deal_title && (
            <>
              , with the lead <strong>{capture.deal_title}</strong>
            </>
          )}
          .
        </p>
      ) : (
        <p>
          Dismissed{capture.triaged_at && ` on ${formatDate(capture.triaged_at)}`}. The inbox will not offer it
          again.
        </p>
      )}
    </section>
  )
}
