import { createFileRoute, Outlet } from '@tanstack/react-router'
import { z } from 'zod'
import { kindOptions } from '../../../interactions'

// Search, kind, each panel's page, and list or calendar, in the URL.
const searchSchema = z.object({
  q: z.string().optional().catch(undefined),
  kind: z
    .enum(kindOptions.map((o) => o.value) as [(typeof kindOptions)[number]['value'], ...(typeof kindOptions)[number]['value'][]])
    .optional()
    .catch(undefined),
  planned: z.number().int().min(2).optional().catch(undefined),
  // The archive instead of the list (#140).
  archived: z.boolean().optional().catch(undefined),
  // Only interactions linked to nothing, to find and fix them (#417).
  unlinked: z.boolean().optional().catch(undefined),
  page: z.number().int().min(2).optional().catch(undefined),
  // The calendar instead of the two lists (#132), by month or by week.
  view: z.enum(['calendar']).optional().catch(undefined),
  span: z.enum(['week']).optional().catch(undefined),
})

export const Route = createFileRoute('/_authed/interactions')({
  validateSearch: searchSchema,
  component: Outlet,
})
