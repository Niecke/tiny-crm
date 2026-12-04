import { createFileRoute, Outlet } from '@tanstack/react-router'
import { z } from 'zod'
import { type TaskSort, taskSortOptions } from '../../../tasks'

// The list's search, the show-done switch and the page live in the URL,
// declared on the parent so the pages below can carry them back.
const searchSchema = z.object({
  q: z.string().optional().catch(undefined),
  done: z.boolean().optional().catch(undefined),
  // Tags picked from GET /tags; a record has to carry all of them (#15).
  // A single ?tag=vip reaches us as a string, not a one-item array.
  tag: z.union([z.string().transform((t) => [t]), z.array(z.string())]).optional().catch(undefined),
  sort: z.enum(taskSortOptions.map((o) => o.value) as [TaskSort, ...TaskSort[]]).optional().catch(undefined),
  // The archive instead of the list (#140).
  archived: z.boolean().optional().catch(undefined),
  page: z.number().int().min(2).optional().catch(undefined),
})

export const Route = createFileRoute('/_authed/tasks')({
  validateSearch: searchSchema,
  component: Outlet,
})
