import type { CurrencyForecast } from '../api/types'
import { formatAmount } from '../deals'
import { bucketLabel } from '../metrics'
import { Panel } from './NumbersPanel'

// The deals in play by expected close month (#692). One table per currency,
// named in the caption, so the amounts fit a phone without a code each. Every
// bucket is a row, an empty one included: a month with nothing closing is an
// answer too.
export function ForecastPanel({ forecast }: { forecast: CurrencyForecast[] }) {
  return (
    <Panel title="When does it close" when="Now">
      <p className="muted small">
        Weighted is value times the deal's own probability, else its stage's default. Overdue deals need a new date.
      </p>
      {forecast.length === 0 && <p className="muted">No deals in play.</p>}
      {forecast.map(({ currency, buckets }) => (
        <div key={currency} className="numbers-scroll">
          <table className="numbers-table forecast-table">
            <caption>{currency}</caption>
            <thead>
              <tr>
                <th scope="col">Expected close</th>
                <th scope="col" className="col-num">
                  Deals
                </th>
                <th scope="col" className="col-num">
                  Value
                </th>
                <th scope="col" className="col-num">
                  Weighted
                </th>
              </tr>
            </thead>
            <tbody>
              {buckets.map((bucket) => (
                <tr key={bucket.month ?? bucket.kind}>
                  <th scope="row">
                    {bucketLabel(bucket)}
                    {bucket.open_ended > 0 && <div className="muted small">{bucket.open_ended} open-ended</div>}
                  </th>
                  <td className="col-num">{bucket.count}</td>
                  <td className="col-num">{formatAmount(bucket.value)}</td>
                  <td className="col-num">{formatAmount(bucket.weighted)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ))}
    </Panel>
  )
}
