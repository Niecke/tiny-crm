import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useRouteContext } from '@tanstack/react-router'
import { type ReactNode, useState } from 'react'
import type { components } from '../api/schema'
import { invalidateContacts } from '../contacts'
import { formatDateTime, formatTimeAgo } from '../format'
import {
  confirmGoogleMatching,
  disconnectGoogle,
  googleConnectUrl,
  googleStatusQuery,
  reportCounts,
  reportSections,
  runGoogleSync,
  type SyncReport,
  type MailPermission,
  turnOffMail,
  turnOffSending,
} from '../googleSync'
import { Button } from './ui/Button'
import { ConfirmDialog } from './ui/ConfirmDialog'

type GoogleStatus = components['schemas']['GoogleStatus']

// The account page's Google card (backend/app/routers/google.py): connect, the
// state of the last contacts sync, the buttons that run one, and mail reading
// and sending.
// The first sync is a dry run the owner has to confirm; until then "Sync now"
// is off and the report offers "Confirm and sync" instead.
export function GoogleSyncCard() {
  const { api } = useRouteContext({ from: '/_authed' })
  const queryClient = useQueryClient()
  const { data: status, error, isPending } = useQuery(googleStatusQuery(api))
  const [report, setReport] = useState<SyncReport | null>(null)
  const [disconnecting, setDisconnecting] = useState(false)

  const refresh = async () => {
    await queryClient.invalidateQueries({ queryKey: googleStatusQuery(api).queryKey })
  }

  const connect = useMutation({
    mutationFn: (permission?: MailPermission) => googleConnectUrl(api, permission),
    // Off to Google's consent screen; it comes back to /account?google=….
    onSuccess: (url) => window.location.assign(url),
  })
  const sync = useMutation({
    mutationFn: (dryRun: boolean) => runGoogleSync(api, dryRun),
    onSuccess: async (result) => {
      setReport(result)
      if (!result.dry_run) await invalidateContacts(queryClient)
    },
    onSettled: refresh,
  })
  const confirm = useMutation({
    mutationFn: async () => {
      await confirmGoogleMatching(api)
      return runGoogleSync(api, false)
    },
    onSuccess: async (result) => {
      setReport(result)
      await invalidateContacts(queryClient)
    },
    onSettled: refresh,
  })
  const disconnect = useMutation({
    mutationFn: () => disconnectGoogle(api),
    onSuccess: async () => {
      setReport(null)
      setDisconnecting(false)
      await refresh()
    },
  })

  const busy = sync.isPending || confirm.isPending
  const failure = sync.error ?? confirm.error ?? connect.error
  // A failed sync is also recorded as the account's last error, which the
  // "Last error" row already shows: say it once.
  const showFailure = failure && failure.message !== status?.last_error

  return (
    <section className="panel google-sync">
      <div className="panel-header">
        <h2>Google</h2>
      </div>
      <div className="panel-body">
        {isPending ? (
          <p className="muted">Loading…</p>
        ) : error ? (
          <p className="form-error">{error.message}</p>
        ) : !status.configured ? (
          <p className="muted">Not set up on this server: the Google OAuth client is not configured.</p>
        ) : !status.connected ? (
          <>
            <p>
              Keep tinyCRM and your phone's address book in step. Every contact here is copied to Google with the label{' '}
              <strong>{status.label}</strong>; phone contacts you give that label come back.
            </p>
            <div className="form-actions">
              <Button onPress={() => connect.mutate(undefined)} isDisabled={connect.isPending}>
                {connect.isPending ? 'Opening Google…' : 'Connect Google'}
              </Button>
            </div>
          </>
        ) : (
          <>
            <ul className="rows">
              <Row label="Connected as">{status.email}</Row>
              <Row label="Last sync">
                {status.last_synced_at ? (
                  <>
                    {formatDateTime(status.last_synced_at)}{' '}
                    <span className="muted">· {formatTimeAgo(status.last_synced_at)}</span>
                  </>
                ) : (
                  <span className="muted">Never</span>
                )}
              </Row>
              <Row label="Conflicts">
                {status.conflict_count > 0 ? (
                  <span title="Fields changed on both sides; the newer change won">{status.conflict_count}</span>
                ) : (
                  <span className="muted">None</span>
                )}
              </Row>
              {status.last_error && (
                <Row label="Last error">
                  <span className="form-error" role="alert">
                    {status.last_error}
                  </span>
                </Row>
              )}
            </ul>
            {!status.matching_confirmed && (
              <p className="muted">Run a dry run first: it shows how your contacts will be matched, and nothing is written until you confirm it.</p>
            )}
            <div className="form-actions">
              <Button variant="quiet" onPress={() => setDisconnecting(true)}>
                Disconnect
              </Button>
              <Button variant="quiet" onPress={() => sync.mutate(true)} isDisabled={busy}>
                {sync.isPending && sync.variables ? 'Checking…' : 'Dry run'}
              </Button>
              <Button onPress={() => sync.mutate(false)} isDisabled={busy || !status.matching_confirmed}>
                {sync.isPending && !sync.variables ? 'Syncing…' : 'Sync now'}
              </Button>
            </div>
          </>
        )}

        {showFailure && (
          <p className="form-error" role="alert">
            {failure.message}
          </p>
        )}

        {report && status?.connected && (
          <SyncReportView
            report={report}
            onConfirm={!status.matching_confirmed && report.dry_run ? () => confirm.mutate() : undefined}
            confirming={confirm.isPending}
          />
        )}

        {status?.configured && status.connected && (
          <MailPart
            mail={status.mail}
            onTurnOn={() => connect.mutate('read')}
            opening={connect.isPending}
            onChange={refresh}
          >
            <SendingPart status={status} onTurnOn={() => connect.mutate('send')} opening={connect.isPending} onChange={refresh} />
          </MailPart>
        )}
      </div>

      <ConfirmDialog
        title="Disconnect Google"
        isOpen={disconnecting}
        onOpenChange={(open) => {
          if (!open) {
            disconnect.reset()
            setDisconnecting(false)
          }
        }}
        onConfirm={() => disconnect.mutate()}
        confirmLabel="Disconnect"
        pendingLabel="Disconnecting…"
        pending={disconnect.isPending}
        error={disconnect.error}
      >
        <p>
          Syncing, mail reading and sending stop and tinyCRM forgets its access to <strong>{status?.email}</strong>. Your contacts
          and filed mails stay, and reconnecting the same account picks up where the contacts sync left off.
        </p>
      </ConfirmDialog>
    </section>
  )
}

function MailPart({
  mail,
  onTurnOn,
  opening,
  onChange,
  children,
}: {
  mail: GoogleStatus['mail']
  onTurnOn: () => void
  opening: boolean
  onChange: () => Promise<void>
  children: ReactNode
}) {
  const { api } = useRouteContext({ from: '/_authed' })
  const [asking, setAsking] = useState(false)
  const off = useMutation({
    mutationFn: () => turnOffMail(api),
    onSuccess: async () => {
      setAsking(false)
      await onChange()
    },
  })

  return (
    <div className="google-mail">
      <h3>Mail</h3>
      {mail?.ai_evaluation && (
        <p>An AI service set up by the operator reads newly filed mails and suggests changes under Approvals.</p>
      )}
      {!mail?.enabled ? (
        <>
          <p>
            tinyCRM can read your Gmail and file the mails you exchange with your contacts, back two years. It stores
            their subject and text; mail with anyone else is not stored, and attachments never are.
          </p>
          <div className="form-actions">
            <Button onPress={onTurnOn} isDisabled={opening}>
              Turn on mail reading
            </Button>
          </div>
        </>
      ) : (
        <>
          <ul className="rows">
            <Row label="Last checked">
              {mail.last_synced_at ? (
                <>
                  {formatDateTime(mail.last_synced_at)}{' '}
                  <span className="muted">· {formatTimeAgo(mail.last_synced_at)}</span>
                </>
              ) : (
                <span className="muted">Not yet, runs every 15 minutes</span>
              )}
            </Row>
            {!!mail.backfill_pending && (
              <Row label="Earlier mail">
                {mail.backfill_pending} {mail.backfill_pending === 1 ? 'address' : 'addresses'} to go
              </Row>
            )}
            {mail.last_error && (
              <Row label="Last error">
                <span className="form-error" role="alert">
                  {mail.last_error}
                </span>
              </Row>
            )}
          </ul>
          <div className="form-actions">
            <Button variant="quiet" onPress={() => setAsking(true)}>
              Turn off mail reading
            </Button>
          </div>
        </>
      )}

      {children}

      <ConfirmDialog
        title="Turn off mail reading"
        isOpen={asking}
        onOpenChange={(open) => {
          if (!open) {
            off.reset()
            setAsking(false)
          }
        }}
        onConfirm={() => off.mutate()}
        confirmLabel="Turn off"
        pendingLabel="Turning off…"
        pending={off.isPending}
        error={off.error}
      >
        <p>
          No more mail is read. Mails already filed stay, and so does the contacts sync. Google keeps the permission until
          you disconnect Google.
        </p>
      </ConfirmDialog>
    </div>
  )
}

function SendingPart({
  status,
  onTurnOn,
  opening,
  onChange,
}: {
  status: GoogleStatus
  onTurnOn: () => void
  opening: boolean
  onChange: () => Promise<void>
}) {
  const { api } = useRouteContext({ from: '/_authed' })
  const off = useMutation({ mutationFn: () => turnOffSending(api), onSettled: onChange })

  return (
    <>
      <h4>Sending</h4>
      {!status.mail_sending ? (
        <>
          <p>Write to a contact on their page or a deal's, and send it through your Gmail.</p>
          <div className="form-actions">
            <Button onPress={onTurnOn} isDisabled={opening}>
              Turn on sending
            </Button>
          </div>
        </>
      ) : (
        <>
          <p>
            Mail is sent as <strong>{status.email}</strong>.
          </p>
          <div className="form-actions">
            <Button variant="quiet" onPress={() => off.mutate()} isDisabled={off.isPending}>
              Turn off sending
            </Button>
          </div>
        </>
      )}
      {off.error && (
        <p className="form-error" role="alert">
          {off.error.message}
        </p>
      )}
    </>
  )
}

function SyncReportView({
  report,
  onConfirm,
  confirming,
}: {
  report: SyncReport
  onConfirm?: () => void
  confirming: boolean
}) {
  const sections = reportSections(report)
  return (
    <div className="google-sync-report" data-testid="google-sync-report">
      <h3>{report.dry_run ? 'Dry run — nothing was written' : 'Synced'}</h3>
      {sections.map((section) => (
        <div key={section.title}>
          <h4>
            {section.title} <span className="muted">({section.items.length})</span>
          </h4>
          <ul>
            {section.items.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
        </div>
      ))}
      <p className="muted">{reportCounts(report)}</p>
      {onConfirm && (
        <div className="form-actions">
          <Button onPress={onConfirm} isDisabled={confirming}>
            {confirming ? 'Syncing…' : 'Confirm and sync'}
          </Button>
        </div>
      )}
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
