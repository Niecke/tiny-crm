import { queryOptions } from '@tanstack/react-query'
import { type Api, unwrap } from './api/client'

// The morning briefing, as data (GET /briefing). The same function builds the
// 07:00 Slack message, so this page and that message agree on what today is
// and what is late — the day counts come from the server, in its timezone.
export const briefingQuery = (api: Api) =>
  queryOptions({
    queryKey: ['briefing'],
    queryFn: () => unwrap(api.GET('/briefing/')),
    // "Today" moves on its own; refetch when the tab comes back into view.
    refetchOnWindowFocus: true,
  })

// The timezone the CRM shows times in: the briefing's, or this browser's
// until the briefing has loaded.
export const briefingTimezone = (timezone: string | undefined) =>
  timezone ?? Intl.DateTimeFormat().resolvedOptions().timeZone
