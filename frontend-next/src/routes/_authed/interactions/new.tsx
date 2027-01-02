import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { createFileRoute, Link } from '@tanstack/react-router'
import { useLeave } from '../../../useLeave'
import { z } from 'zod'
import type { InteractionCreate } from '../../../api/types'
import { InteractionForm } from '../../../components/InteractionForm'
import { Button } from '../../../components/ui/Button'
import { channelState, contactQuery } from '../../../contacts'
import { invalidateDeals } from '../../../deals'
import { createInteraction, interactionQuery, invalidateInteractions } from '../../../interactions'
import { invalidateTasks } from '../../../tasks'

// Logged from a record page, the entry starts linked to that record, and
// saving goes back there.
const searchSchema = z.object({
  contactId: z.string().optional().catch(undefined),
  organizationId: z.string().optional().catch(undefined),
  dealId: z.string().optional().catch(undefined),
  projectId: z.string().optional().catch(undefined),
  // "Log this email" (#131) and a deal's "Log call": the kind the form starts
  // on. Not `kind`, which is the list's filter and is carried through this page.
  log: z.enum(['email', 'call']).optional().catch(undefined),
})

export const Route = createFileRoute('/_authed/interactions/new')({
  validateSearch: searchSchema,
  component: NewInteraction,
})

function NewInteraction() {
  const { api } = Route.useRouteContext()
  const { contactId, organizationId, dealId, projectId, log, ...filters } = Route.useSearch()
  const queryClient = useQueryClient()
  const leave = useLeave({ to: '/interactions', search: filters })
  // A mail logged to someone who may not be emailed must not suggest writing
  // again. The form reads its defaults once, so it waits for the contact.
  const logged = useQuery({
    ...contactQuery(api, contactId ?? ''),
    enabled: log === 'email' && contactId !== undefined,
  })

  const mutation = useMutation({
    mutationFn: (body: InteractionCreate) => createInteraction(api, body),
    onSuccess: async (saved) => {
      queryClient.setQueryData(interactionQuery(api, saved.id).queryKey, saved)
      // A letter or email can have filed a follow-up task and moved a draft
      // deal to lead (#254).
      await Promise.all([
        invalidateInteractions(queryClient),
        invalidateTasks(queryClient),
        invalidateDeals(queryClient),
      ])
      await leave()
    },
  })

  return (
    <div className="page page-narrow">
      <Link to="/interactions" search={filters} className="back-link">
        ← Interactions
      </Link>
      <header className="page-header">
        <h1>{log === 'email' ? 'Log this email' : log === 'call' ? 'Log call' : 'Log interaction'}</h1>
      </header>
      {logged.isLoading ? (
        <p className="muted">Loading…</p>
      ) : (
        <InteractionForm
          preset={{
            kind: log,
            // Unticked too if the contact could not be loaded.
            follow_up:
              log !== 'email' ||
              contactId === undefined ||
              (logged.data !== undefined && channelState(logged.data).emailAllowed),
            contact_id: contactId,
            organization_id: organizationId,
            deal_id: dealId,
            project_id: projectId,
          }}
          onSubmit={(body) => mutation.mutate(body)}
          submitLabel="Save"
          pending={mutation.isPending}
          error={mutation.error}
          cancel={
            <Button variant="quiet" onPress={() => void leave()}>
              Cancel
            </Button>
          }
        />
      )}
    </div>
  )
}
