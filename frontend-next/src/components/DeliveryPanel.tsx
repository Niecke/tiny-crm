import type { DeliveryMetrics, ProjectMoney } from '../api/types'
import { moneyPair } from '../metrics'
import { AttentionItem } from './AttentionItem'
import { Panel } from './NumbersPanel'

// The Delivery panel (#271, DASHBOARD.md group F): the projects under way, the
// ones finished in the period, and the ones nothing has happened on.
export function DeliveryPanel({ delivery, period }: { delivery: DeliveryMetrics; period: string }) {
  return (
    <Panel title="Delivery" when={`Now · ${period}`}>
      <ul className="rows">
        <li>
          <span className="label">Running</span>
          <span className="row-side">
            <Projects money={delivery.running} />
          </span>
        </li>
        <li>
          <span className="label">Completed {period.toLowerCase()}</span>
          <span className="row-side">
            <Projects money={delivery.completed} />
          </span>
        </li>
      </ul>
      <ul className="rows numbers-attention">
        <AttentionItem
          row={delivery.quiet_projects}
          label="Running projects with no activity in 30 days"
          link={{ to: '/projects', search: { quiet: true } }}
        />
      </ul>
      <p className="muted small">
        The value is that of the deal each project links to, counted once however many projects share it.
      </p>
    </Panel>
  )
}

// How many projects, what their deals are worth per currency, and how many
// have no deal to take a value from.
function Projects({ money }: { money: ProjectMoney }) {
  if (money.projects === 0) return <span className="muted">none</span>
  return (
    <>
      {money.projects} {money.projects === 1 ? 'project' : 'projects'}
      {money.value.map((m) => {
        const pair = moneyPair(m)
        return (
          <span key={m.currency}>
            <span className="muted"> · </span>
            {pair.amount}
            {pair.openEnded && <span className="muted"> · {pair.openEnded}</span>}
          </span>
        )
      })}
      {money.without_deal > 0 && <span className="muted"> · {money.without_deal} with no deal</span>}
    </>
  )
}
