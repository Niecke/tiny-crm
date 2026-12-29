import { createFileRoute, Outlet } from '@tanstack/react-router'
import { z } from 'zod'

// The list's search, switches and page live in the URL, declared on the parent
// so a note's page can carry them back.
const searchSchema = z.object({
  q: z.string().optional().catch(undefined),
  // Only notes linked to nothing.
  unlinked: z.boolean().optional().catch(undefined),
  archived: z.boolean().optional().catch(undefined),
  page: z.number().int().min(2).optional().catch(undefined),
})

export const Route = createFileRoute('/_authed/notes')({
  validateSearch: searchSchema,
  component: Outlet,
})
