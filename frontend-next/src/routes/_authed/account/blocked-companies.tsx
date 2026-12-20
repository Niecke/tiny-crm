import { createFileRoute, Link } from '@tanstack/react-router'
import { z } from 'zod'
import { BlockedCompanies } from '../../../components/BlockedCompanies'

const searchSchema = z.object({
  page: z.number().int().min(1).optional().catch(undefined),
})

export const Route = createFileRoute('/_authed/account/blocked-companies')({
  validateSearch: searchSchema,
  component: BlockedCompaniesPage,
})

function BlockedCompaniesPage() {
  const { api } = Route.useRouteContext()
  const { page = 1 } = Route.useSearch()
  const navigate = Route.useNavigate()

  return (
    <div className="page page-narrow">
      <Link to="/account" className="back-link">
        ← Account
      </Link>
      <header className="page-header">
        <h1>Blocked companies</h1>
        <p>
          Companies that must not be written to or collected again, for example after an objection. Blocking deletes
          the company's lead data at once. A block is deleted three years after its date.
        </p>
      </header>
      <BlockedCompanies
        api={api}
        page={page}
        onPageChange={(next) => void navigate({ search: { page: next > 1 ? next : undefined } })}
      />
    </div>
  )
}
