import { queryOptions, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from '@tanstack/react-router'
import { type Api, ApiError, unwrap } from '../api/client'
import type { IntegrationRead } from '../api/types'
import { meQuery } from '../auth'
import { formatDateTime, formatTimeAgo } from '../format'
import { testResearchSettings } from '../research'
import { Button } from './ui/Button'

type Key = IntegrationRead['key']

// Under 'system', so the System page's Recheck button asks this again.
const integrationsQuery = (api: Api) =>
  queryOptions({
    queryKey: ['system', 'integrations'],
    queryFn: () => unwrap(api.GET('/admin/integrations')),
    retry: false,
    refetchInterval: 30_000,
  })

const TEXT: Record<Key, { name: string; about: string }> = {
  mail: { name: 'Mail sending', about: 'Invites, password resets, the briefing and the digest, through Brevo.' },
  inbox: { name: 'Email inbox', about: 'Filing mail sent by BCC, and incoming mail.' },
  paperless: { name: 'Paperless', about: 'Handing documents over to Paperless-ngx.' },
  research: { name: 'AI research', about: 'Research on contacts and organizations with each user’s own provider.' },
  cards: { name: 'Business card scanning', about: 'Reading a photographed card into a contact.' },
  letter_pdf: { name: 'Letter PDFs', about: 'Printing letters with your company’s letterhead.' },
  google: { name: 'Google Contacts sync', about: 'Two-way sync of contacts, per account.' },
  briefing: { name: 'Morning briefing and weekly digest', about: 'Sent on schedule by the worker.' },
  slack: { name: 'Slack webhook', about: 'Where a briefing goes for accounts that chose Slack.' },
  object_store: { name: 'Object store', about: 'Where document files are kept.' },
  worker: { name: 'Background worker', about: 'Sends mail and runs everything that takes a while.' },
}

// The state of every integration (#605). The endpoints are for superusers, so
// for anyone else there is no section and no request.
export function Integrations({ api }: { api: Api }) {
  const me = useQuery(meQuery(api))
  return me.data?.is_superuser ? <Panel api={api} /> : null
}

function Panel({ api }: { api: Api }) {
  const list = useQuery(integrationsQuery(api))
  return (
    <section className="panel" aria-labelledby="integrations-heading">
      <div className="panel-header">
        <h2 id="integrations-heading">Integrations</h2>
      </div>
      <div className="panel-body">
        {list.error && (
          <p className="small" role="alert">
            <span className="badge" data-tone="danger">
              Could not load
            </span>{' '}
            <span className="mono muted">{list.error.message}</span>
          </p>
        )}
        {list.isPending && <p className="muted">Checking…</p>}
        {list.data && (
          <ul className="rows integrations">
            {list.data.map((item) => (
              // `asOf` moves with every poll, so the ages do too.
              <Integration key={item.key} api={api} item={item} asOf={list.dataUpdatedAt} />
            ))}
          </ul>
        )}
      </div>
    </section>
  )
}

function badge(item: IntegrationRead): { label: string; tone?: 'success' | 'warning' | 'danger' } {
  switch (item.state) {
    case 'set_up':
      return { label: 'Set up', tone: 'success' }
    case 'failing':
      // The worker is not called: it reports, or stops doing so.
      return { label: item.key === 'worker' ? 'Failing' : 'Last call failed', tone: 'danger' }
    case 'unknown':
      return { label: 'Unknown', tone: 'warning' }
    case 'not_set_up':
      // Neutral: an integration nobody uses is not a fault.
      return { label: 'Not set up' }
  }
}

const WHERE = { api: ' in the API', worker: ' in the worker', both: '', app: '' }

function Integration({ api, item, asOf }: { api: Api; item: IntegrationRead; asOf: number }) {
  const { name, about } = TEXT[item.key]
  const queryClient = useQueryClient()
  const test = useMutation({
    mutationFn: async (): Promise<{ ok: boolean; error?: string | null }> => {
      if (item.key !== 'research') {
        return unwrap(api.POST('/admin/integrations/{key}/test', { params: { path: { key: item.key } } }))
      }
      // AI research is per user: this tries the admin's own provider.
      const { llm, search } = await testResearchSettings(api)
      const failed = [llm, search].find((check) => check && !check.ok)
      return { ok: !failed, error: failed?.error }
    },
    onSettled: () => queryClient.invalidateQueries({ queryKey: integrationsQuery(api).queryKey }),
  })
  const tooSoon = test.error instanceof ApiError && test.error.detail === 'TEST_TOO_SOON'
  const { label, tone } = badge(item)
  const now = new Date(asOf)

  return (
    <li>
      <div className="integration-main">
        <p>
          <strong>{name}</strong>{' '}
          <span className="badge" data-tone={tone}>
            {label}
          </span>
        </p>
        <p className="muted small">{about}</p>
        {item.state === 'unknown' && <p className="small">No worker has reported yet</p>}
        {item.missing.length > 0 && (
          <p className="small">
            Missing:{' '}
            {item.missing.map((setting, index) => (
              <span key={setting.name}>
                {index > 0 && ', '}
                {item.key === 'letter_pdf' ? (
                  <Link to="/account/company">{setting.name}</Link>
                ) : (
                  <code className="mono">{setting.name}</code>
                )}
                {WHERE[setting.where]}
              </span>
            ))}
          </p>
        )}
        {(item.last_failed_at || item.last_error) && (
          <p className="small">
            {item.last_failed_at && (
              <span title={formatDateTime(item.last_failed_at)}>{formatTimeAgo(item.last_failed_at, now)}</span>
            )}
            {item.last_failed_at && item.last_error && ': '}
            <span className="muted">{item.last_error}</span>
          </p>
        )}
        {item.detail && <p className="muted small">{item.detail}</p>}
        {item.key === 'inbox' && item.state !== 'not_set_up' && (
          <p className="muted small">
            {item.last_ok_at ? (
              <span title={formatDateTime(item.last_ok_at)}>
                Last mail handled {formatTimeAgo(item.last_ok_at, now)}
              </span>
            ) : (
              'Nothing received yet'
            )}
          </p>
        )}
        {item.pools.length > 0 && (
          <ul className="integration-pools small">
            {item.pools.map((pool) => (
              <li key={pool.pool}>
                {pool.pool} · queues: {pool.queues.join(', ')} · {pool.concurrency}{' '}
                {pool.concurrency === 1 ? 'slot' : 'slots'} ·{' '}
                <span title={formatDateTime(pool.reported_at)}>reported {formatAge(pool.reported_at, asOf)}</span>
                {pool.stale && (
                  <>
                    {' '}
                    <span className="badge" data-tone="warning">
                      stale
                    </span>
                  </>
                )}
              </li>
            ))}
          </ul>
        )}
        <p className="small" role="status">
          {test.error
            ? tooSoon
              ? 'One test a minute. Try again shortly.'
              : test.error.message
            : test.data && (test.data.ok ? 'Works' : test.data.error)}
        </p>
      </div>
      {item.testable && (
        <Button
          variant="quiet"
          aria-label={`Test ${name}`}
          isDisabled={test.isPending}
          onPress={() => test.mutate()}
        >
          {test.isPending ? 'Testing…' : 'Test'}
        </Button>
      )}
    </li>
  )
}

// Reports come every minute, so "now" for anything under one would say nothing.
function formatAge(iso: string, now: number): string {
  const seconds = Math.max(0, Math.floor((now - Date.parse(iso)) / 1000))
  return seconds < 60 ? `${seconds} s ago` : formatTimeAgo(iso, new Date(now))
}
