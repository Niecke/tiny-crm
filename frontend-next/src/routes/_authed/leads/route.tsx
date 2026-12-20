import { createFileRoute, Outlet } from '@tanstack/react-router'
import { z } from 'zod'

const searchSchema = z.object({
  q: z.string().optional().catch(undefined),
  score: z.number().int().min(1).max(10).optional().catch(undefined),
  verdict: z.enum(['hot', 'warm', 'watch', 'not_a_fit']).optional().catch(undefined),
  city: z.string().optional().catch(undefined),
  industry: z.string().optional().catch(undefined),
  status: z.enum(['checked', 'contacted', 'dnc']).optional().catch(undefined),
  page: z.number().int().min(2).optional().catch(undefined),
})

export const Route = createFileRoute('/_authed/leads')({
  validateSearch: searchSchema,
  component: Outlet,
})
