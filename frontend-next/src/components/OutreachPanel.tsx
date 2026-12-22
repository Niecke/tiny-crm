import { Link } from '@tanstack/react-router'
import type { MoneyByCurrency, OutreachMetrics } from '../api/types'
import { formatMoney } from '../deals'
import { formatPeriod, rateText } from '../metrics'
import { useScrollToHash } from '../useScrollToHash'
import { Panel, Pending } from './NumbersPanel'

// The Outreach panel (#550, DASHBOARD.md group G): is the work getting
// answers. Always the same fixed windows, whatever the period switch says; the
// weekly digest mail is rendered from the same response, so the two agree.
// The LinkedIn figures are not built yet and say so.
export function OutreachPanel({ outreach }: { outreach: OutreachMetrics }) {
  useScrollToHash('outreach', true)
  const { last_week: week, last_90_days: quarter, rates } = outreach

  const rows: { label: string; week: number; quarter: number }[] = [
    { label: 'Letters sent', week: week.letters_sent, quarter: quarter.letters_sent },
    { label: 'Inbound', week: week.inbound, quarter: quarter.inbound },
    { label: 'Conversations', week: week.conversations, quarter: quarter.conversations },
    { label: 'Deals moved forward', week: week.deals_moved_forward, quarter: quarter.deals_moved_forward },
    { label: 'Sequences stopped by a reply', week: week.sequences_replied, quarter: quarter.sequences_replied },
  ]
  const rateRows = [
    { label: 'Letter → reply', rate: rates.letter_to_reply },
    { label: 'Reply → meeting', rate: rates.reply_to_meeting },
    { label: 'Meeting → offer', rate: rates.meeting_to_offer },
    { label: 'Offer → won', rate: rates.offer_to_won },
  ]

  return (
    <Panel id="outreach" title="Outreach" when="Fixed windows · the period switch does not apply">
      <div className="numbers-scroll">
        <table className="numbers-table numbers-table-wrap">
          <caption>Done, not planned</caption>
          <thead>
            <tr>
              <th scope="col">What</th>
              <th scope="col" className="col-num">
                Last week
                <span className="muted small"> · {formatPeriod(week.start, week.end)}</span>
              </th>
              <th scope="col" className="col-num">
                Last 90 days
              </th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.label}>
                <th scope="row">{r.label}</th>
                <td className="col-num">{r.week}</td>
                <td className="col-num">{r.quarter}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="numbers-activity">
        <div className="numbers-activity-col">
          <h3>Now</h3>
          <ul className="rows">
            <li>
              <span className="label">Open offers</span>
              <span className="row-side">{offersText(outreach.open_offers)}</span>
            </li>
            <li>
              <span className="label">Sequence steps due by Sunday</span>
              <span className="row-side">{outreach.sequence_steps_due}</span>
            </li>
            <li>
              <span className="label">Keep in touch due</span>
              <span className="row-side" data-tone={outreach.keep_in_touch_due > 0 ? 'warning' : undefined}>
                <Link to="/keep-in-touch">{outreach.keep_in_touch_due}</Link>
              </span>
            </li>
            <li>
              <span className="label">Active partnerships</span>
              <span className="row-side">
                {outreach.partnerships.active} of {outreach.partnerships.total}{' '}
                <span className="muted">· goal 1–2</span>
              </span>
            </li>
            <li>
              <span className="label">Overdue tasks</span>
              <span className="row-side" data-tone={outreach.overdue_tasks > 0 ? 'warning' : undefined}>
                {outreach.overdue_tasks} <span className="muted">· target 0</span>
              </span>
            </li>
          </ul>
          <h3>New conversations last week, by source</h3>
          {week.new_conversations_by_source.length === 0 ? (
            <p className="muted small">None.</p>
          ) : (
            <ul className="rows">
              {week.new_conversations_by_source.map((s) => (
                <li key={s.source ?? 'none'}>
                  <span className="label">{s.source ? s.source.replaceAll('_', ' ') : 'not recorded'}</span>
                  <span className="row-side">{s.count}</span>
                </li>
              ))}
            </ul>
          )}
        </div>
        <div className="numbers-activity-col">
          <h3>How far it gets · last {daysBetween(rates.start, rates.end)} days</h3>
          <ul className="rows">
            {rateRows.map((r) => (
              <li key={r.label}>
                <span className="label">{r.label}</span>
                <span className="row-side">{rateText(r.rate)}</span>
              </li>
            ))}
          </ul>
        </div>
      </div>

      <Pending
        what="LinkedIn requests and replies"
        why="Needs a LinkedIn interaction kind."
        issue={550}
        lines={1}
      />
    </Panel>
  )
}

// Open offers are one figure per currency: amounts are never added across them.
function offersText(offers: MoneyByCurrency[]): string {
  if (offers.length === 0) return 'none'
  return offers
    .map((o) => {
      const openEnded = o.open_ended > 0 ? `, ${o.open_ended} without an amount` : ''
      return `${o.count} (${formatMoney(o.value, o.currency)}${openEnded})`
    })
    .join(' · ')
}

function daysBetween(start: string, end: string): number {
  return Math.round((Date.parse(end) - Date.parse(start)) / 86_400_000)
}
