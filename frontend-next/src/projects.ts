import { keepPreviousData, type QueryClient, queryOptions } from '@tanstack/react-query'
import { type Api, unwrap } from './api/client'
import type { ProjectCreate, ProjectRead, ProjectUpdate } from './api/types'
import { PAGE_SIZE, PICKER_LIMIT } from './contacts'

// Where a project stands, from its dates alone: finished once the end date
// has passed, upcoming until the start date, running in between.
export type ProjectStatus = 'active' | 'upcoming' | 'completed'

export const statusLabels: Record<ProjectStatus, string> = {
  active: 'Active',
  upcoming: 'Upcoming',
  completed: 'Completed',
}

const today = () => {
  const d = new Date()
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}

export function statusOf(p: Pick<ProjectRead, 'start_date' | 'end_date'>, on = today()): ProjectStatus {
  if (p.end_date && p.end_date < on) return 'completed'
  if (p.start_date > on) return 'upcoming'
  return 'active'
}

export const projectsQuery = (
  api: Api,
  { q, quiet, archived, page = 1 }: { q?: string; quiet?: boolean; archived?: boolean; page?: number },
) =>
  queryOptions({
    queryKey: ['projects', 'list', { q, quiet, archived, page }],
    queryFn: () =>
      unwrap(
        api.GET('/projects/', {
          params: {
            query: {
              search: q || undefined,
              quiet: quiet || undefined,
              archived: archived || undefined,
              skip: (page - 1) * PAGE_SIZE,
              limit: PAGE_SIZE,
            },
          },
        }),
      ),
    placeholderData: keepPreviousData,
  })

// The projects a deal paid for (#119), live ones only, like every list.
export const dealProjectsQuery = (api: Api, dealId: string) =>
  queryOptions({
    queryKey: ['projects', 'linked', { deal_id: dealId }],
    queryFn: () => unwrap(api.GET('/projects/', { params: { query: { deal_id: dealId, limit: PAGE_SIZE } } })),
  })

export const projectQuery = (api: Api, id: string) =>
  queryOptions({
    queryKey: ['projects', 'detail', id],
    queryFn: () => unwrap(api.GET('/projects/{project_id}', { params: { path: { project_id: id } } })),
  })

// Suggestions for a project picker, by name. Ten is plenty for a dropdown.
export const projectOptionsQuery = (api: Api, search: string) =>
  queryOptions({
    queryKey: ['projects', 'options', search],
    queryFn: () => unwrap(api.GET('/projects/', { params: { query: { search: search || undefined, limit: PICKER_LIMIT } } })),
    placeholderData: keepPreviousData,
  })

export const createProject = (api: Api, body: ProjectCreate) => unwrap(api.POST('/projects/', { body }))

// Only the fields sent are changed; the link lists, when sent, replace what is
// stored.
// `version` makes the save conditional — see useEditVersion (#142).
export const updateProject = (api: Api, id: string, body: ProjectUpdate, version?: number) =>
  unwrap(api.PATCH('/projects/{project_id}', { params: { path: { project_id: id } }, body: { ...body, version } }))

export const deleteProject = (api: Api, id: string) =>
  unwrap(api.DELETE('/projects/{project_id}', { params: { path: { project_id: id } } }))

export const archiveProject = (api: Api, id: string) =>
  unwrap(api.POST('/projects/{project_id}/archive', { params: { path: { project_id: id } } }))

export const restoreProject = (api: Api, id: string) =>
  unwrap(api.POST('/projects/{project_id}/restore', { params: { path: { project_id: id } } }))

// Documents list their projects too (project_ids), from the same link table,
// and deals list the projects they paid for.
export const invalidateProjects = (queryClient: QueryClient) =>
  Promise.all([
    queryClient.invalidateQueries({ queryKey: ['projects'] }),
    queryClient.invalidateQueries({ queryKey: ['deals'] }),
    // A finished project is a reason on the keep-in-touch list (#551).
    queryClient.invalidateQueries({ queryKey: ['keep-in-touch'] }),
    queryClient.invalidateQueries({ queryKey: ['documents'], predicate: (q) => q.queryKey[1] !== 'content' && q.queryKey[1] !== 'preview' }),
  ])
