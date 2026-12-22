import { createFileRoute, Link } from '@tanstack/react-router'
import { CompanySettings } from '../../../components/CompanySettingsForm'

export const Route = createFileRoute('/_authed/account/company')({
  component: CompanyPage,
})

function CompanyPage() {
  const { api } = Route.useRouteContext()

  return (
    <div className="page page-narrow">
      <Link to="/account" className="back-link">
        ← Account
      </Link>
      <header className="page-header">
        <h1>Company</h1>
        <p>Printed on every user's letters: the letterhead, the footer and the privacy notice.</p>
      </header>

      <CompanySettings
        api={api}
        cancel={
          <Link to="/account" className="button button-quiet">
            Cancel
          </Link>
        }
      />
    </div>
  )
}
