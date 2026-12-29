import { useQuery } from '@tanstack/react-query'
import type { Api } from './api/client'
import { linkedDocumentsQuery } from './documents'
import { linkedInteractionsQuery } from './interactions'
import { dealLettersQuery } from './letters'
import { linkedNotesQuery } from './notes'
import { dealProjectsQuery } from './projects'
import { linkedTasksQuery } from './tasks'

export const dealTabs = ['tasks', 'interactions', 'documents', 'letters', 'projects', 'notes'] as const
export type DealTabId = (typeof dealTabs)[number]

// The number on each tab of the deal page, shown before the tab is opened, so
// every linked list is loaded with the page. The section components ask for the
// same queries with `refetchOnMount: false`: this hook already keeps their
// cache entries loaded, and without it each tab would fetch its list again when
// it is opened. A write still refetches them, through invalidation.
export function useDealTabCounts(api: Api, dealId: string, showDone: boolean): Record<DealTabId, number | undefined> {
  const tasks = useQuery(linkedTasksQuery(api, { deal_id: dealId }, showDone))
  const interactions = useQuery(linkedInteractionsQuery(api, { deal_id: dealId }))
  const documents = useQuery(linkedDocumentsQuery(api, { deal_id: dealId }))
  const projects = useQuery(dealProjectsQuery(api, dealId))
  const letters = useQuery(dealLettersQuery(api, dealId))
  const notes = useQuery(linkedNotesQuery(api, { deal_id: dealId }))
  return {
    tasks: tasks.data?.total,
    interactions: interactions.data?.total,
    documents: documents.data?.total,
    letters: letters.data?.total,
    projects: projects.data?.total,
    notes: notes.data?.total,
  }
}
