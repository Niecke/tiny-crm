import { type QueryClient, queryOptions } from '@tanstack/react-query'
import { z } from 'zod'
import { type Api, unwrap } from './api/client'

// The `tag` search param of the four tagged lists (#15): tags picked from
// GET /tags, every one of which a record has to carry. The router JSON-parses
// each value, so a hand-written ?tag=2024 or ?tag=true arrives as a number or
// a boolean, and a single ?tag=vip as a string rather than a one-item array.
const tagParam = z.union([z.string(), z.number(), z.boolean(), z.null()]).transform(String)
export const tagSearch = z
  .union([tagParam.transform((t) => [t]), z.array(tagParam)])
  .optional()
  .catch(undefined)

// `archived`: the tags of archived records, for the archive views' filter (#15).
export const tagsQuery = (api: Api, archived = false) =>
  queryOptions({
    queryKey: ['tags', { archived }],
    queryFn: () => unwrap(api.GET('/tags', { params: { query: { archived } } })),
    staleTime: 60_000,
  })

export const invalidateTags = (queryClient: QueryClient) =>
  queryClient.invalidateQueries({ queryKey: ['tags'] })
