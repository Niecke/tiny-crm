import { useQuery, type UseQueryResult } from '@tanstack/react-query'
import { type ReactNode, useState } from 'react'
import { aiUsageQuery, featureName, formatCost, monthName, tenantAiUsageQuery } from '../aiUsage'
import type { Api } from '../api/client'
import type { TenantUsageMonth, UsageMonth, UsageTotals } from '../api/types'
import { meQuery } from '../auth'
import { Select } from './ui/Select'

// The Account page's panel: the signed-in user's own requests.
export function AiUsage({ api }: { api: Api }) {
  const usage = useQuery(aiUsageQuery(api))
  return <Panel id="ai-usage-heading" title="AI usage" usage={usage} />
}

// The System page's panel: everybody's. The endpoint is for superusers, so for
// anyone else there is no section and no request.
export function TenantAiUsage({ api }: { api: Api }) {
  const me = useQuery(meQuery(api))
  return me.data?.is_superuser ? <TenantPanel api={api} /> : null
}

function TenantPanel({ api }: { api: Api }) {
  const usage = useQuery(tenantAiUsageQuery(api))
  return (
    <Panel
      id="tenant-ai-usage-heading"
      title="AI usage (all users)"
      usage={usage}
      unpricedHint="Set AI_PRICES_EUR for a model without a price."
    >
      {(month) => (
        <>
          {month.by_model.some((row) => row.feature.startsWith('research')) && (
            <p className="small muted">AI research figures are as reported by each user's own AI endpoint.</p>
          )}
          <ByUser month={month} />
        </>
      )}
    </Panel>
  )
}

function Panel<T extends UsageMonth>({
  id,
  title,
  usage,
  unpricedHint,
  children,
}: {
  id: string
  title: string
  usage: UseQueryResult<T[]>
  unpricedHint?: string
  children?: (month: T) => ReactNode
}) {
  const [picked, setPicked] = useState('')
  // The newest until another is picked.
  const month = usage.data?.find((m) => m.month === picked) ?? usage.data?.[0]

  return (
    <section className="panel" aria-labelledby={id}>
      <div className="panel-header">
        <h2 id={id}>{title}</h2>
      </div>
      <div className="panel-body ai-usage">
        {usage.error && (
          <p className="small" role="alert">
            <span className="badge" data-tone="danger">
              Could not load
            </span>{' '}
            <span className="mono muted">{usage.error.message}</span>
          </p>
        )}
        {usage.isPending && <p className="muted">Loading…</p>}
        {usage.data && !month && <p className="muted">No AI requests yet.</p>}
        {month && (
          <>
            <Select
              label="Month"
              options={(usage.data ?? []).map((m) => ({ value: m.month, label: monthName(m.month) }))}
              value={month.month}
              onChange={setPicked}
            />
            <Totals totals={month} />
            {month.unpriced > 0 && (
              <p className="small">
                {month.unpriced === 1 ? '1 request has' : `${month.unpriced} requests have`} no cost (no price for the
                model, or no token counts), so the total is incomplete. {unpricedHint}
              </p>
            )}
            <ByModel month={month} />
            {children?.(month)}
          </>
        )}
      </div>
    </section>
  )
}

function Totals({ totals }: { totals: UsageTotals }) {
  return (
    <p className="ai-usage-totals">
      <span>{totals.requests === 1 ? '1 request' : `${totals.requests.toLocaleString()} requests`}</span>
      {totals.failed > 0 && <span>{totals.failed.toLocaleString()} failed</span>}
      <span>{totals.input_tokens.toLocaleString()} tokens in</span>
      <span>{totals.output_tokens.toLocaleString()} tokens out</span>
      <span>Cost {formatCost(totals.cost_eur)}</span>
    </p>
  )
}

function ByModel({ month }: { month: UsageMonth }) {
  return (
    <table className="table ai-usage-table" aria-label="By feature and model">
      <thead>
        <tr>
          <th>Feature</th>
          <th>Model</th>
          <NumberHeads />
        </tr>
      </thead>
      <tbody>
        {month.by_model.map((row) => (
          <tr key={`${row.feature} ${row.provider} ${row.model}`}>
            <td>{featureName(row.feature)}</td>
            <td className="ai-usage-long">
              {row.model} <span className="muted small">{row.provider}</span>
            </td>
            <Numbers totals={row} />
          </tr>
        ))}
      </tbody>
    </table>
  )
}

function ByUser({ month }: { month: TenantUsageMonth }) {
  return (
    <table className="table ai-usage-table" aria-label="By user">
      <thead>
        <tr>
          <th>User</th>
          <NumberHeads />
        </tr>
      </thead>
      <tbody>
        {month.by_user.map((row) => (
          <tr key={row.user_id ?? 'none'}>
            <td className="ai-usage-long">{row.name ?? 'System or deleted user'}</td>
            <Numbers totals={row} />
          </tr>
        ))}
      </tbody>
    </table>
  )
}

function NumberHeads() {
  return (
    <>
      <th className="col-num">Requests</th>
      <th className="col-num col-optional">Tokens in</th>
      <th className="col-num col-optional">Tokens out</th>
      <th className="col-num">Cost</th>
    </>
  )
}

function Numbers({ totals }: { totals: UsageTotals }) {
  return (
    <>
      <td className="col-num">
        {totals.requests.toLocaleString()}
        {totals.failed > 0 && <span className="ai-usage-note">{totals.failed.toLocaleString()} failed</span>}
      </td>
      <td className="col-num col-optional">{totals.input_tokens.toLocaleString()}</td>
      <td className="col-num col-optional">{totals.output_tokens.toLocaleString()}</td>
      <td className="col-num">
        {formatCost(totals.cost_eur)}
        {totals.unpriced > 0 && <span className="ai-usage-note">{totals.unpriced.toLocaleString()} without cost</span>}
      </td>
    </>
  )
}
