import { useQuery } from '@tanstack/react-query'
import { createFileRoute, Link } from '@tanstack/react-router'
import { ResearchSettingsForm } from '../../../components/ResearchSettingsForm'
import { researchSettingsQuery } from '../../../research'

export const Route = createFileRoute('/_authed/account/ai-research')({
  component: AiResearch,
})

function AiResearch() {
  const { api } = Route.useRouteContext()
  const { data, error, isPending } = useQuery(researchSettingsQuery(api))

  return (
    <div className="page page-narrow">
      <Link to="/account" className="back-link">
        ← Account
      </Link>
      <header className="page-header">
        <h1>AI research</h1>
        <p>
          Your own AI provider, used by “Research with AI” on contacts and organizations. What it finds waits under
          Approvals; nothing changes a record until you say so.
        </p>
      </header>

      {isPending ? (
        <p className="muted">Loading…</p>
      ) : error ? (
        <p className="form-error">{error.message}</p>
      ) : (
        <ResearchSettingsForm
          api={api}
          settings={data}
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
