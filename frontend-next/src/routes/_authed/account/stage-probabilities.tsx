import { useQuery } from '@tanstack/react-query'
import { createFileRoute, Link } from '@tanstack/react-router'
import { StageProbabilityForm } from '../../../components/StageProbabilityForm'
import { stageProbabilitiesQuery } from '../../../deals'

export const Route = createFileRoute('/_authed/account/stage-probabilities')({
  component: StageProbabilities,
})

// The default win probability per stage in play (#120). A deal with no
// probability of its own is weighted with its stage's default; the default is
// never written into the deal, so changing it here moves every such deal.
function StageProbabilities() {
  const { api } = Route.useRouteContext()
  const { data, error, isPending } = useQuery(stageProbabilitiesQuery(api))

  return (
    <div className="page page-narrow">
      <Link to="/account" className="back-link">
        ← Account
      </Link>
      <header className="page-header">
        <h1>Stage probabilities</h1>
        <p>
          The chance of winning a deal in each stage, used for the weighted pipeline when a deal has no probability of
          its own. A probability typed on a deal always wins. Arithmetic on numbers you chose, not a prediction.
        </p>
      </header>

      {isPending ? (
        <p className="muted">Loading…</p>
      ) : error ? (
        <p className="form-error">{error.message}</p>
      ) : (
        <StageProbabilityForm
          api={api}
          rows={data}
          cancel={
            <Link to="/account" className="button button-quiet">
              Cancel
            </Link>
          }
        />
      )}
    </div>
  )
}
