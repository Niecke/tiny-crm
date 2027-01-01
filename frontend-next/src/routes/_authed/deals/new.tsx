import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { createFileRoute, Link, useNavigate } from '@tanstack/react-router'
import { z } from 'zod'
import type { DealCreate } from '../../../api/types'
import { DealForm } from '../../../components/DealForm'
import { contactQuery } from '../../../contacts'
import { createDeal, dealQuery, invalidateDeals } from '../../../deals'

// "New deal" on a contact's page starts the form with that contact.
const searchSchema = z.object({
  contactId: z.string().optional().catch(undefined),
})

export const Route = createFileRoute('/_authed/deals/new')({
  validateSearch: searchSchema,
  component: NewDeal,
})

function NewDeal() {
  const { api } = Route.useRouteContext()
  const { contactId, ...filters } = Route.useSearch()
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  // The form reads its defaults once, so it waits for the contact.
  const contact = useQuery({ ...contactQuery(api, contactId ?? ''), enabled: contactId !== undefined })

  const mutation = useMutation({
    mutationFn: (body: DealCreate) => createDeal(api, body),
    onSuccess: async (deal) => {
      queryClient.setQueryData(dealQuery(api, deal.id).queryKey, deal)
      await invalidateDeals(queryClient)
      await navigate({ to: '/deals/$dealId', params: { dealId: deal.id }, search: filters, replace: true })
    },
  })

  return (
    <div className="page page-narrow">
      <Link to="/deals" search={filters} className="back-link">
        ← Deals
      </Link>
      <header className="page-header">
        <h1>New deal</h1>
      </header>
      {/* Not again once it has failed: a retry must not clear a form being filled in. */}
      {contact.isLoading && contact.errorUpdateCount === 0 ? (
        <p className="muted">Loading…</p>
      ) : (
        <DealForm
          preset={{
            contact: contact.data && { id: contact.data.id, name: contact.data.name },
            organization: contact.data?.organization_id
              ? { id: contact.data.organization_id, name: contact.data.organization_name ?? '' }
              : undefined,
          }}
          onSubmit={(body) => mutation.mutate(body)}
          submitLabel="Create deal"
          pending={mutation.isPending}
          error={mutation.error}
          cancel={
            <Link to="/deals" search={filters} className="button button-quiet">
              Cancel
            </Link>
          }
        />
      )}
    </div>
  )
}
