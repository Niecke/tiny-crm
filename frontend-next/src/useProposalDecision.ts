import { type QueryClient, useMutation, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { type Api, ApiError } from './api/client'
import type { ProposalRead } from './api/types'
import { invalidateContacts } from './contacts'
import { invalidateDeals } from './deals'
import { invalidateInteractions } from './interactions'
import { invalidateProfiles } from './profiles'
import { invalidateProjects } from './projects'
import { type Approval, approveProposal, rejectProposal } from './proposals'
import { invalidateSequences } from './sequences'
import { invalidateTasks } from './tasks'

type Decision = { proposal: ProposalRead; approval?: Approval; reject?: { reason: string } }

type Page = { items: ProposalRead[]; total: number }

// Approve and reject, from the Approvals inbox. The card leaves the list at
// once, so a click feels instant; if the request fails it comes back, with the
// reason, instead of the decision silently not having happened. The mutation
// lives here, in the page, and not in the card: the card is gone by the time
// the answer arrives, and a callback tied to it would never run.
export function useProposalDecision(api: Api) {
  const queryClient = useQueryClient()
  const [errors, setErrors] = useState<Record<string, string>>({})

  const mutation = useMutation({
    mutationFn: ({ proposal, approval, reject }: Decision) =>
      reject ? rejectProposal(api, proposal.id, reject.reason) : approveProposal(api, proposal.id, approval),
    onMutate: async ({ proposal }) => {
      await queryClient.cancelQueries({ queryKey: ['proposals'] })
      setErrors((current) => Object.fromEntries(Object.entries(current).filter(([id]) => id !== proposal.id)))
      const lists = queryClient.getQueriesData<Page>({ queryKey: ['proposals', 'list'] })
      const count = queryClient.getQueryData<{ pending: number }>(['proposals', 'count'])
      queryClient.setQueriesData<Page>({ queryKey: ['proposals', 'list', 'pending'] }, (page) =>
        page && { ...page, items: page.items.filter((p) => p.id !== proposal.id), total: page.total - 1 },
      )
      queryClient.setQueryData(['proposals', 'count'], count && { pending: Math.max(0, count.pending - 1) })
      return { lists, count }
    },
    onError: (error, { proposal }, context) => {
      for (const [key, data] of context?.lists ?? []) queryClient.setQueryData(key, data)
      queryClient.setQueryData(['proposals', 'count'], context?.count)
      const message = error instanceof ApiError ? decisionMessage(error) : 'The request failed.'
      setErrors((current) => ({ ...current, [proposal.id]: message }))
    },
    onSettled: (_data, _error, { proposal }) => invalidateAfterDecision(queryClient, proposal),
  })

  return {
    approve: (proposal: ProposalRead, approval?: Approval) => mutation.mutate({ proposal, approval }),
    reject: (proposal: ProposalRead, reason: string) => mutation.mutate({ proposal, reject: { reason } }),
    errors,
  }
}

// A refused approval answers 422 with FastAPI's list of errors, one per
// problem in the payload (a wrong type, an unknown field, a missing link).
// Word each as "field: message", with the field taken from `loc` after
// "payload", so the card says what to change. Anything else keeps the
// message unwrap gave it.
export function decisionMessage(error: ApiError): string {
  const { detail } = error
  if (!Array.isArray(detail)) return error.message
  const lines = detail
    .filter((item): item is { msg: string; loc?: unknown } => typeof item?.msg === 'string')
    .map(({ msg, loc }) => {
      const path = Array.isArray(loc) ? [...loc] : []
      if (path[0] === 'body') path.shift()
      if (path[0] === 'payload') path.shift()
      return path.length ? `${path.join('.')}: ${msg}` : msg
    })
  return lines.length ? lines.join('; ') : error.message
}

// The inbox and the badge, then whatever the change touched, through the same
// helpers the entity's own pages use after a write, so tag suggestions,
// organization counts, the briefing and timelines are not left stale.
async function invalidateAfterDecision(queryClient: QueryClient, proposal: ProposalRead) {
  const kinds = {
    contact: invalidateContacts,
    organization: (qc: QueryClient) =>
      Promise.all([qc.invalidateQueries({ queryKey: ['organizations'] }), qc.invalidateQueries({ queryKey: ['contacts'] })]),
    deal: invalidateDeals,
    task: invalidateTasks,
    lead_candidate: (qc: QueryClient) => qc.invalidateQueries({ queryKey: ['leads'] }),
    // Starting a sequence opens a task on the deal.
    sequence_enrollment: invalidateSequences,
    // Creating or renaming a profile also touches its review task.
    profile: invalidateProfiles,
    // A project can link existing tasks, which show it in turn.
    project: (qc: QueryClient) => Promise.all([invalidateProjects(qc), invalidateTasks(qc)]),
    // A letter or email can also file its follow-up task and move a draft deal.
    interaction: (qc: QueryClient) =>
      Promise.all([invalidateInteractions(qc), invalidateTasks(qc), invalidateDeals(qc)]),
  }
  // Approving a proposal that builds on others approves those too (#539), and
  // they can be of any type: refresh every kind of record then.
  const touched = proposal.depends_on.length ? Object.values(kinds) : [kinds[proposal.entity_type]]
  await Promise.all([
    queryClient.invalidateQueries({ queryKey: ['proposals'] }),
    queryClient.invalidateQueries({ queryKey: ['count'] }),
    ...touched.map((invalidate) => invalidate(queryClient)),
  ])
}
