import { useQuery } from '@tanstack/react-query'
import { createFileRoute, Link, useNavigate } from '@tanstack/react-router'
import { useState } from 'react'
import { ApiError } from '../../../../api/client'
import { ArchiveButton, ArchivedNotice } from '../../../../components/Archive'
import { Fact, Facts, Notes, ProfileMain } from '../../../../components/RecordPage'
import { TaskList } from '../../../../components/TaskList'
import { formatDay, localDay } from '../../../../format'
import {
  archiveProfile,
  deleteProfile,
  isOverdue,
  profileQuery,
  rateLabel,
  restoreProfile,
  statusLabel,
  todayIso,
  typeLabel,
} from '../../../../profiles'
import { linkedTasksQuery, useToggleDone } from '../../../../tasks'
import { useArchive } from '../../../../useArchive'
import { cadenceLabel, safeUrl } from '../../../../watches'

export const Route = createFileRoute('/_authed/profiles/$profileId/')({
  component: ProfileDetail,
})

function ProfileDetail() {
  const { api } = Route.useRouteContext()
  const { profileId } = Route.useParams()
  const filters = Route.useSearch()
  const navigate = useNavigate()
  const profile = useQuery(profileQuery(api, profileId))
  // The open review task; completing it stamps "last reviewed".
  const tasks = useQuery(linkedTasksQuery(api, { profile_id: profileId }, false))
  const taskToggle = useToggleDone(api)
  const [now] = useState(() => Date.now())
  const [today] = useState(() => todayIso())

  const archiving = useArchive({
    queryKey: profileQuery(api, profileId).queryKey,
    archive: () => archiveProfile(api, profileId),
    restore: () => restoreProfile(api, profileId),
    remove: () => deleteProfile(api, profileId),
    leave: () => navigate({ to: '/profiles', search: filters, replace: true }),
  })

  const back = (
    <Link to="/profiles" search={filters} className="back-link">
      ← Profiles
    </Link>
  )

  if (profile.isPending || profile.error) {
    return (
      <div className="page">
        {back}
        {profile.isPending ? (
          <p className="muted">Loading…</p>
        ) : (
          <p className="form-error">
            {profile.error instanceof ApiError && profile.error.status === 404
              ? 'This profile does not exist, or was deleted.'
              : profile.error.message}
          </p>
        )}
      </div>
    )
  }

  const p = profile.data
  const overdue = isOverdue(p, today)
  const rate = rateLabel(p)

  return (
    <div className="page page-record">
      {back}

      <ArchivedNotice record={p} noun="profile" name={p.name} archiving={archiving}>
        Its review tasks stay, no longer linked to it.
      </ArchivedNotice>

      <header className="page-header page-header-row">
        <div className="page-header">
          <h1>{p.name}</h1>
          <p>
            {typeLabel(p.type)} · {statusLabel(p.status)}
            {p.organization_id && (
              <>
                {' · '}
                <Link to="/organizations/$organizationId" params={{ organizationId: p.organization_id }}>
                  {p.organization_name}
                </Link>
              </>
            )}
          </p>
        </div>
        {!p.archived_at && (
          <div className="header-actions">
            <ArchiveButton archiving={archiving} />
            <Link to="/profiles/$profileId/edit" params={{ profileId }} search={filters} className="button button-quiet">
              Edit
            </Link>
          </div>
        )}
      </header>

      <section className="panel sweep-bar" data-due={overdue || undefined}>
        <div className="row-main">
          <strong>
            {overdue ? 'Review overdue' : 'Next review'} · due {formatDay(p.review_due_on)}
          </strong>
          <span className="row-meta">
            {p.last_reviewed_on ? `Last reviewed ${formatDay(p.last_reviewed_on)}` : 'Never reviewed'} ·{' '}
            {cadenceLabel(p)}
          </span>
        </div>
      </section>

      <div className="profile">
        <ProfileMain>
          <Facts>
            {p.profile_url && (
              <Fact label="Profile URL">
                <a href={safeUrl(p.profile_url)} target="_blank" rel="noreferrer">
                  {p.profile_url}
                </a>
              </Fact>
            )}
            {p.login && <Fact label="Login">{p.login}</Fact>}
            {rate && <Fact label="Day rate">{rate}</Fact>}
            {p.availability && <Fact label="Availability">{p.availability}</Fact>}
            {p.contact_id && (
              <Fact label="Contact person">
                <Link to="/contacts/$contactId" params={{ contactId: p.contact_id }}>
                  {p.contact_name}
                </Link>
              </Fact>
            )}
            {p.last_contact_on && <Fact label="Last contact">{formatDay(p.last_contact_on)}</Fact>}
          </Facts>
          {p.notes && <Notes>{p.notes}</Notes>}
        </ProfileMain>

        <section className="panel" aria-labelledby="review-heading">
          <div className="panel-header">
            <h2 id="review-heading">Review task</h2>
          </div>
          <div className="panel-body">
            {taskToggle.error && (
              <p className="form-error" role="alert">
                Could not update the task: {taskToggle.error.message}
              </p>
            )}
            {taskToggle.repeated && (
              <p className="notice" role="status">
                Reviewed. The next review is due {formatDay(localDay(taskToggle.repeated.due))}.
              </p>
            )}
            {tasks.isPending ? (
              <p className="muted">Loading…</p>
            ) : tasks.error ? (
              <p className="form-error">{tasks.error.message}</p>
            ) : tasks.data.items.length === 0 ? (
              <p className="muted">No open review task.</p>
            ) : (
              <TaskList
                tasks={tasks.data.items}
                onToggle={taskToggle.toggle}
                pendingId={taskToggle.pendingId}
                now={now}
              />
            )}
          </div>
        </section>
      </div>
    </div>
  )
}
