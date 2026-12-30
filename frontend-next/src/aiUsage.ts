import { queryOptions } from '@tanstack/react-query'
import { type Api, unwrap } from './api/client'

// What the AI requests used and cost (backend/app/routers/ai_usage.py).

export const aiUsageQuery = (api: Api) =>
  queryOptions({
    queryKey: ['ai-usage'],
    queryFn: () => unwrap(api.GET('/ai-usage')),
  })

// Every user's, for superusers. Under 'system', so the System page's Recheck
// button asks again.
export const tenantAiUsageQuery = (api: Api) =>
  queryOptions({
    queryKey: ['system', 'ai-usage'],
    queryFn: () => unwrap(api.GET('/admin/ai-usage')),
    retry: false,
  })

const FEATURES: Record<string, string> = {
  business_card: 'Business cards',
  research: 'AI research',
  research_test: 'AI research test',
  mail_evaluation: 'Mail evaluation',
}

export const featureName = (feature: string) => FEATURES[feature] ?? feature

const costFormat = new Intl.NumberFormat(undefined, {
  style: 'currency',
  currency: 'EUR',
  minimumFractionDigits: 2,
  maximumFractionDigits: 4,
})

// Null is "no price", which is not zero.
export const formatCost = (cost: string | null) => (cost === null ? '—' : costFormat.format(Number(cost)))

// "2026-12" as "December 2026". Local parts, so no timezone moves the month.
export function monthName(month: string): string {
  const [year, number] = month.split('-').map(Number)
  return new Date(year, number - 1, 1).toLocaleDateString(undefined, { month: 'long', year: 'numeric' })
}
