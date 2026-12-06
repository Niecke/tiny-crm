import type { WeightedMoney } from '../api/types'
import { moneyPair, probabilitySources } from '../metrics'

// The weighted pipeline row of the Numbers page (#120): one amount per
// currency, and how many deals were weighted with a typed probability or
// their stage's default.
export function WeightedPipeline({ weighted }: { weighted: WeightedMoney[] }) {
  return (
    <li>
      <span className="label">Weighted pipeline (typed or stage default)</span>
      <span className="row-side">
        {weighted.length === 0 ? (
          <span className="muted">nothing</span>
        ) : (
          weighted.map((m) => {
            const pair = moneyPair(m)
            return (
              <span key={m.currency} className="numbers-money">
                {pair.amount}
                {pair.openEnded && <span className="muted"> · {pair.openEnded}</span>}
                <span className="muted"> · {probabilitySources(m)}</span>
              </span>
            )
          })
        )}
      </span>
    </li>
  )
}
