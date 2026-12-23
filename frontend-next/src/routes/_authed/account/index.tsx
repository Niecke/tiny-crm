import { useQuery } from '@tanstack/react-query'
import { createFileRoute, Link } from '@tanstack/react-router'
import type { ReactNode } from 'react'
import { z } from 'zod'
import { meQuery } from '../../../auth'
import { CalendarFeedCard } from '../../../components/CalendarFeedCard'
import { DataExportCard } from '../../../components/DataExportCard'
import { GoogleSyncCard } from '../../../components/GoogleSyncCard'
import { MailInboxCard } from '../../../components/MailInboxCard'
import { NotificationsCard } from '../../../components/NotificationsCard'
import { Segmented } from '../../../components/ui/Segmented'
import { formatDateTime, formatTimeAgo } from '../../../format'
import { connectOutcome } from '../../../googleSync'
import { type UiTheme, useSetTheme } from '../../../theme'

// Google's consent screen comes back here (backend/app/routers/google.py).
const searchSchema = z.object({
  google: z.string().optional().catch(undefined),
})

export const Route = createFileRoute('/_authed/account/')({
  validateSearch: searchSchema,
  component: AccountPage,
})

const THEMES: { value: UiTheme; label: string }[] = [
  { value: 'classic', label: 'Classic' },
  { value: 'new', label: 'New' },
]

// Who is signed in, and the things they can change about it. The guard has
// already loaded /users/me, so this renders from the cache without a request.
function AccountPage() {
  const { api } = Route.useRouteContext()
  const { data: me, error, isPending } = useQuery(meQuery(api))
  const outcome = connectOutcome(Route.useSearch().google)
  const setTheme = useSetTheme(api)

  return (
    <div className="page page-narrow">
      <header className="page-header">
        <h1>Account</h1>
        <p>The user this browser is signed in as.</p>
      </header>

      {isPending ? (
        <p className="muted">Loading…</p>
      ) : error ? (
        <p className="form-error">{error.message}</p>
      ) : (
        <section className="panel">
          <div className="panel-body">
            <ul className="rows">
              <Row label="Name">{me.name || <span className="muted">—</span>}</Row>
              <Row label="Email">{me.email}</Row>
              <Row label="Password last changed">
                {me.password_changed_at ? (
                  <>
                    {formatDateTime(me.password_changed_at)}{' '}
                    <span className="muted">· {formatTimeAgo(me.password_changed_at)}</span>
                  </>
                ) : (
                  <span className="muted">Never changed</span>
                )}
              </Row>
              <Row label="Two-factor sign-in">
                {me.mfa_enabled_at ? (
                  <>
                    On <span className="muted">· since {formatDateTime(me.mfa_enabled_at)}</span>
                  </>
                ) : (
                  <span className="muted">Off</span>
                )}
              </Row>
            </ul>
          </div>
        </section>
      )}

      {me && (
        <section className="panel appearance">
          <div className="panel-header">
            <h2>Appearance</h2>
          </div>
          <div className="panel-body">
            {/* Applies at once: the cached account changes before the save returns. */}
            <Segmented label="Theme" options={THEMES} value={me.ui_theme} onChange={(t) => setTheme.mutate(t)} />
            <p className="muted">
              New follows your system's light or dark mode. Saved to your account, so it applies on every device.
            </p>
            {setTheme.error && (
              <p className="form-error" role="alert">
                {setTheme.error.message}
              </p>
            )}
          </div>
        </section>
      )}

      <NotificationsCard api={api} />

      <div className="form-actions account-actions">
        <Link to="/system" className="button button-quiet">
          System status
        </Link>
        <Link to="/account/letter-sender" className="button button-quiet">
          Letter sender
        </Link>
        {me?.is_superuser && (
          <Link to="/account/company" className="button button-quiet">
            Company
          </Link>
        )}
        <Link to="/account/stage-probabilities" className="button button-quiet">
          Stage probabilities
        </Link>
        <Link to="/account/sequences" className="button button-quiet">
          Sequences
        </Link>
        <Link to="/account/api-tokens" className="button button-quiet">
          API tokens
        </Link>
        <Link to="/account/ai-research" className="button button-quiet">
          AI research
        </Link>
        <Link to="/account/blocked-companies" className="button button-quiet">
          Blocked companies
        </Link>
        <Link to="/account/mfa" className="button button-quiet">
          Two-factor sign-in
        </Link>
        <Link to="/account/password" className="button">
          Change password
        </Link>
      </div>

      {outcome && (
        <p className="google-sync-outcome" data-tone={outcome.tone} role="status">
          {outcome.text}
        </p>
      )}
      <GoogleSyncCard />
      <CalendarFeedCard />
      <MailInboxCard />
      <DataExportCard api={api} />
    </div>
  )
}

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <li>
      <span className="label">{label}</span>
      <span>{children}</span>
    </li>
  )
}
