import { type QueryClient, queryOptions } from '@tanstack/react-query'
import { type Api, unwrap } from './api/client'

// `archived`: the tags of archived records, for the archive views' filter (#15).
export const tagsQuery = (api: Api, archived = false) =>
  queryOptions({
    queryKey: ['tags', { archived }],
    queryFn: () => unwrap(api.GET('/tags', { params: { query: { archived } } })),
    staleTime: 60_000,
  })

export const invalidateTags = (queryClient: QueryClient) =>
  queryClient.invalidateQueries({ queryKey: ['tags'] })
