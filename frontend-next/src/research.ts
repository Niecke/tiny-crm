import { queryOptions } from '@tanstack/react-query'
import { type Api, unwrap } from './api/client'
import type { ResearchFocus, ResearchRun, ResearchSettingsUpdate, ResearchTarget } from './api/types'

// AI research (backend/app/routers/research.py): the user's own LLM and search
// provider, and the runs that stage proposals from what they find.

export const researchSettingsQuery = (api: Api) =>
  queryOptions({
    queryKey: ['research', 'settings'],
    queryFn: () => unwrap(api.GET('/research/settings')),
  })

export const saveResearchSettings = (api: Api, body: ResearchSettingsUpdate) =>
  unwrap(api.PUT('/research/settings', { body }))

export const deleteResearchSettings = (api: Api) => unwrap(api.DELETE('/research/settings'))

export const testResearchSettings = (api: Api) => unwrap(api.POST('/research/settings/test'))

export const isActive = (run: ResearchRun | null | undefined) =>
  run?.status === 'queued' || run?.status === 'running'

// How often the record page asks while a run is on its way.
export const RUN_POLL_MS = 3000

export const latestRunQuery = (api: Api, targetType: ResearchTarget, targetId: string) =>
  queryOptions({
    queryKey: ['research', 'run', targetType, targetId],
    queryFn: () =>
      unwrap(
        api.GET('/research/runs/latest', { params: { query: { target_type: targetType, target_id: targetId } } }),
      ),
    refetchInterval: (query) => (isActive(query.state.data) ? RUN_POLL_MS : false),
  })

export const startResearch = (api: Api, targetType: ResearchTarget, targetId: string, focus: ResearchFocus) =>
  unwrap(api.POST('/research/runs', { body: { target_type: targetType, target_id: targetId, focus } }))

export const focusOptions = (targetType: ResearchTarget): { value: ResearchFocus; label: string }[] => [
  { value: 'full', label: 'Full profile audit' },
  { value: 'contact_details', label: 'Find missing phone & address' },
  ...(targetType === 'organization' ? [{ value: 'executives' as const, label: 'Discover key executives' }] : []),
]
