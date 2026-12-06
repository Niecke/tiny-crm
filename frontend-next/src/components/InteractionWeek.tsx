import { type CalendarDate, isSameDay, today } from '@internationalized/date'
import { useQuery } from '@tanstack/react-query'
import { Link, useRouteContext } from '@tanstack/react-router'
import { useEffect, useMemo, useState } from 'react'
import type { InteractionRead } from '../api/types'
import { formatTime } from '../format'
import { calendarInteractionsQuery, isPlanned, kindLabel, startOfWeekMonday } from '../interactions'
import { Button } from './ui/Button'

// One week, Monday to Sunday, as seven columns of what is on each day (stacked
// on a phone). Days are days in the briefing's timezone, as in the month grid
// (InteractionCalendar), so an entry sits under the day its shown time is on.
export function InteractionWeek({ timezone }: { timezone: string }) {
  const { api } = useRouteContext({ from: '/_authed' })
  const zone = timezone
  const dayKey = useMemo(() => new Intl.DateTimeFormat('en-CA', { timeZone: zone }), [zone])
  const [monday, setMonday] = useState<CalendarDate>(() => startOfWeekMonday(today(zone)))
  const [now, setNow] = useState(() => Date.now())

  // A planned entry turns into a logged one as its time passes.
  useEffect(() => {
    const tick = () => setNow(Date.now())
    const timer = setInterval(tick, 60_000)
    window.addEventListener('focus', tick)
    return () => {
      clearInterval(timer)
      window.removeEventListener('focus', tick)
    }
  }, [])

  const days = Array.from({ length: 7 }, (_, n) => monday.add({ days: n }))
  // Inclusive bounds, as the month grid sends them: a millisecond short of
  // the next Monday.
  const range = {
    occurred_after: monday.toDate(zone).toISOString(),
    occurred_before: new Date(monday.add({ days: 7 }).toDate(zone).getTime() - 1).toISOString(),
  }
  const interactions = useQuery(calendarInteractionsQuery(api, range))

  const byDay = useMemo(() => {
    const found = new Map<string, InteractionRead[]>()
    for (const i of interactions.data?.items ?? []) {
      const day = dayKey.format(new Date(i.occurred_at))
      const list = found.get(day)
      if (list) list.push(i)
      else found.set(day, [i])
    }
    for (const list of found.values()) list.sort((a, b) => Date.parse(a.occurred_at) - Date.parse(b.occurred_at))
    return found
  }, [interactions.data, dayKey])

  const thisWeek = startOfWeekMonday(today(zone))
  const current = today(zone)

  return (
    <section className="panel interaction-week" aria-label="Week">
      <div className="panel-body" data-stale={interactions.isPlaceholderData || undefined}>
        <header className="calendar-header">
          <Button variant="quiet" onPress={() => setMonday(monday.subtract({ weeks: 1 }))} aria-label="Previous week">
            ‹
          </Button>
          <h2 className="calendar-heading">{weekLabel(monday, zone)}</h2>
          <Button variant="quiet" onPress={() => setMonday(thisWeek)} isDisabled={isSameDay(monday, thisWeek)}>
            Today
          </Button>
          <Button variant="quiet" onPress={() => setMonday(monday.add({ weeks: 1 }))} aria-label="Next week">
            ›
          </Button>
        </header>
        {interactions.error && <p className="form-error">{interactions.error.message}</p>}
        <ol className="week-grid">
          {days.map((day) => {
            const items = byDay.get(day.toString()) ?? []
            return (
              <li key={day.toString()} className="week-day" data-today={isSameDay(day, current) || undefined}>
                <h3 className="week-day-heading">{dayLabel(day, zone)}</h3>
                {interactions.isPending ? null : items.length === 0 ? (
                  <p className="muted small">—</p>
                ) : (
                  <ul className="week-items">
                    {items.map((i) => (
                      <li key={i.id} className="week-item">
                        <span
                          className="calendar-dot"
                          data-state={isPlanned(i, now) && !i.done ? 'planned' : 'logged'}
                          aria-hidden="true"
                        />
                        <Link to="/interactions/$interactionId" params={{ interactionId: i.id }} className="row-link">
                          <span className="week-item-meta">
                            {formatTime(i.occurred_at, zone)} · {kindLabel(i.kind)}
                            {isPlanned(i, now) && !i.done && <span className="sr-only"> (planned)</span>}
                          </span>
                          <span className="week-item-subject">{i.subject}</span>
                        </Link>
                      </li>
                    ))}
                  </ul>
                )}
              </li>
            )
          })}
        </ol>
      </div>
    </section>
  )
}

const dayLabel = (date: CalendarDate, zone: string) =>
  date.toDate(zone).toLocaleDateString(undefined, { timeZone: zone, weekday: 'short', day: 'numeric', month: 'short' })

const weekLabel = (monday: CalendarDate, zone: string) => {
  const format = (d: CalendarDate) =>
    d.toDate(zone).toLocaleDateString(undefined, { timeZone: zone, day: 'numeric', month: 'short', year: 'numeric' })
  return `${format(monday)} – ${format(monday.add({ days: 6 }))}`
}
