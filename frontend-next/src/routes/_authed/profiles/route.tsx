import { createFileRoute, Outlet } from '@tanstack/react-router'
import { z } from 'zod'
import { statusOptions, typeOptions } from '../../../profiles'

const searchSchema = z.object({
  q: z.string().optional().catch(undefined),
  type: z
    .enum(typeOptions.map((o) => o.value) as ['agency', 'job_board', 'directory', 'social', 'partner_program'])
    .optional()
    .catch(undefined),
  status: z
    .enum(
      statusOptions.map((o) => o.value) as [
        'registered',
        'cv_submitted',
        'framework_contract',
        'active_in_project',
        'paused',
        'outdated',
        'deleted',
      ],
    )
    .optional()
    .catch(undefined),
  // Oldest review first is the default and is left out of the URL.
  sort: z.enum(['-last_reviewed']).optional().catch(undefined),
  // The archive instead of the list (#140).
  archived: z.boolean().optional().catch(undefined),
  page: z.number().int().min(2).optional().catch(undefined),
})

export const Route = createFileRoute('/_authed/profiles')({
  validateSearch: searchSchema,
  component: Outlet,
})
