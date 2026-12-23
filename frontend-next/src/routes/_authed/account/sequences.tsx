import { createFileRoute, Link } from '@tanstack/react-router'
import { SequenceTemplates } from '../../../components/SequenceTemplates'

export const Route = createFileRoute('/_authed/account/sequences')({
  component: SequencesPage,
})

function SequencesPage() {
  const { api } = Route.useRouteContext()
  return (
    <div className="page page-narrow">
      <Link to="/account" className="back-link">
        ← Account
      </Link>
      <header className="page-header">
        <h1>Sequences</h1>
        <p>
          Outreach as a series of steps. Start one on a deal and only the current step has a task; finishing or
          skipping it creates the next. A reply, a deal that moves past lead, or Stop ends it. Nothing is ever sent
          automatically.
        </p>
      </header>
      <SequenceTemplates api={api} />
    </div>
  )
}
