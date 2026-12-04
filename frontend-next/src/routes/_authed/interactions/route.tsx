import { createFileRoute, Outlet } from '@tanstack/react-router'
import { z } from 'zod'
import { directionOptions, kindOptions } from '../../../interactions'

// Search, kind, direction, and each panel's page, in the URL.
const searchSchema = z.object({
  q: z.string().optional().catch(undefined),
  kind: z
    .enum(kindOptions.map((o) => o.value) as [(typeof kindOptions)[number]['value'], ...(typeof kindOptions)[number]['value'][]])
    .optional()
    .catch(undefined),
  direction: z
    .enum(
      directionOptions.map((o) => o.value) as [
        (typeof directionOptions)[number]['value'],
        ...(typeof directionOptions)[number]['value'][],
      ],
    )
    .optional()
    .catch(undefined),
  planned: z.number().int().min(2).optional().catch(undefined),
  // The archive instead of the list (#140).
  archived: z.boolean().optional().catch(undefined),
  // Only interactions linked to nothing, to find and fix them (#417).
  unlinked: z.boolean().optional().catch(undefined),
  page: z.number().int().min(2).optional().catch(undefined),
})

export const Route = createFileRoute('/_authed/interactions')({
  validateSearch: searchSchema,
  component: Outlet,
})
