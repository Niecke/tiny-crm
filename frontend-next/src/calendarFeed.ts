import { queryOptions } from '@tanstack/react-query'
import { type Api, unwrap } from './api/client'
import type { components } from './api/schema'

// The private .ics feed (backend/app/auth/calendar_feed.py). The status never
// holds the token; only the response that turns the feed on or resets it does.
export type CalendarFeedStatus = components['schemas']['CalendarFeedStatus']
export type CalendarFeedCreated = components['schemas']['CalendarFeedCreated']

export const calendarFeedQuery = (api: Api) =>
  queryOptions({
    queryKey: ['calendar-feed'],
    queryFn: () => unwrap(api.GET('/users/me/calendar-feed')),
  })

// Turns the feed on, or replaces its link: the old one stops working.
export const createCalendarFeed = (api: Api) => unwrap(api.POST('/users/me/calendar-feed'))

export const deleteCalendarFeed = (api: Api) => unwrap(api.DELETE('/users/me/calendar-feed'))

// The URL a calendar app subscribes to: the API's base (config.json's apiUrl,
// which may be relative, e.g. "/api") plus the feed's path.
export function feedUrl(apiUrl: string, path: string, origin: string = window.location.origin): string {
  return new URL(apiUrl, origin).href.replace(/\/$/, '') + path
}
