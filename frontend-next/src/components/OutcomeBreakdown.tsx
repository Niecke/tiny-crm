import type { OutcomeMetrics } from '../api/types'
import { labelOf, sourceOptions } from '../contacts'
import { lostCategoryOptions } from '../deals'
import { dealsText, moneyPair, percent } from '../metrics'

// Why deals were lost and which source wins (#271), under "Did it come off".
// Only decided deals are here, so with none there is a sentence, never a 0%.
export function OutcomeBreakdown({ outcomes, period }: { outcomes: OutcomeMetrics; period: string }) {
  const { lost_reasons: reasons, by_source: sources } = outcomes
  return (
    <>
      <h3>Why deals were lost</h3>
      {reasons.length === 0 ? (
        <p className="muted small">Nothing lost {period.toLowerCase()}.</p>
      ) : (
        <ul className="rows" aria-label="Why deals were lost">
          {reasons.map((r) => (
            <li key={r.category ?? 'none'}>
              <span className="label">{r.category ? labelOf(lostCategoryOptions, r.category) : 'Not recorded'}</span>
              <span className="row-side">{dealsText(r.count)}</span>
            </li>
          ))}
        </ul>
      )}

      <h3>By source</h3>
      {sources.length === 0 ? (
        <p className="muted small">Nothing decided {period.toLowerCase()}.</p>
      ) : (
        <ul className="rows" aria-label="By source">
          {sources.map((s) => (
            <li key={s.source ?? 'none'} className="numbers-source">
              <span className="label">{s.source ? labelOf(sourceOptions, s.source) : 'Not recorded'}</span>
              <span className="row-side">
                won {s.won} of {s.won + s.lost}
                {s.win_rate != null && <span className="muted"> · {percent(s.win_rate)}%</span>}
                {s.won_value.map((m) => {
                  const pair = moneyPair(m)
                  return (
                    <span key={m.currency}>
                      <span className="muted"> · </span>
                      {pair.amount}
                      {pair.openEnded && <span className="muted"> · {pair.openEnded}</span>}
                    </span>
                  )
                })}
              </span>
            </li>
          ))}
        </ul>
      )}
    </>
  )
}
