import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useRouteContext } from '@tanstack/react-router'
import { type ReactNode, useState } from 'react'
import { calendarFeedQuery, createCalendarFeed, deleteCalendarFeed, feedUrl } from '../calendarFeed'
import { formatDateTime, formatTimeAgo } from '../format'
import { Button } from './ui/Button'
import { ConfirmDialog } from './ui/ConfirmDialog'

// The account page's calendar feed card (backend/app/routers/calendar_feed.py):
// turn the private .ics link on, reset it, or turn it off. The link holds the
// token, so it is shown only in the response that made it and kept here in
// state, never stored: leave the page and it is gone.
export function CalendarFeedCard() {
  const { api, config } = useRouteContext({ from: '/_authed' })
  const queryClient = useQueryClient()
  const { data: status, error, isPending } = useQuery(calendarFeedQuery(api))
  const [url, setUrl] = useState<string | null>(null)
  const [copied, setCopied] = useState(false)
  const [confirming, setConfirming] = useState<'reset' | 'off' | null>(null)

  const refresh = () => queryClient.invalidateQueries({ queryKey: calendarFeedQuery(api).queryKey })

  const create = useMutation({
    mutationFn: () => createCalendarFeed(api),
    onSuccess: async (created) => {
      setUrl(feedUrl(config.apiUrl, created.path))
      setCopied(false)
      setConfirming(null)
      await refresh()
    },
  })
  const turnOff = useMutation({
    mutationFn: () => deleteCalendarFeed(api),
    onSuccess: async () => {
      setUrl(null)
      setConfirming(null)
      await refresh()
    },
  })

  async function copy(text: string) {
    try {
      await navigator.clipboard.writeText(text)
      setCopied(true)
    } catch {
      setCopied(false)
    }
  }

  function closeDialog(open: boolean) {
    if (!open) {
      create.reset()
      turnOff.reset()
      setConfirming(null)
    }
  }

  return (
    <section className="panel calendar-feed">
      <div className="panel-header">
        <h2>Calendar feed</h2>
      </div>
      <div className="panel-body">
        <p>
          Subscribe to your interactions, planned meetings included, from Google Calendar, Apple Calendar or Thunderbird. The
          feed is read-only. <strong>Anyone who has the link can read it</strong>, so keep it private and reset it if it leaks.
        </p>
        {isPending ? (
          <p className="muted">Loading…</p>
        ) : error ? (
          <p className="form-error">{error.message}</p>
        ) : !status.enabled ? (
          <div className="form-actions">
            <Button onPress={() => create.mutate()} isDisabled={create.isPending}>
              {create.isPending ? 'Turning on…' : 'Turn on calendar feed'}
            </Button>
          </div>
        ) : (
          <>
            {url && (
              <div className="calendar-feed-url">
                <p>
                  Add this URL to your calendar app as a subscription. <strong>It is shown only once.</strong>
                </p>
                <div className="calendar-feed-copy">
                  <input
                    className="input"
                    readOnly
                    value={url}
                    aria-label="Calendar feed URL"
                    data-testid="calendar-feed-url"
                    onFocus={(event) => event.currentTarget.select()}
                  />
                  <Button variant="quiet" onPress={() => copy(url)}>
                    {copied ? 'Copied' : 'Copy'}
                  </Button>
                </div>
              </div>
            )}
            <ul className="rows">
              <Row label="Created">{status.created_at ? formatDateTime(status.created_at) : '—'}</Row>
              <Row label="Last fetched">
                {status.last_used_at ? (
                  <>
                    {formatDateTime(status.last_used_at)} <span className="muted">· {formatTimeAgo(status.last_used_at)}</span>
                  </>
                ) : (
                  <span className="muted">Never</span>
                )}
              </Row>
            </ul>
            <div className="form-actions">
              <Button variant="quiet" onPress={() => setConfirming('off')}>
                Turn off
              </Button>
              <Button variant="quiet" onPress={() => setConfirming('reset')}>
                Reset link
              </Button>
            </div>
          </>
        )}
        {create.isError && confirming === null && (
          <p className="form-error" role="alert">
            {create.error.message}
          </p>
        )}
      </div>

      <ConfirmDialog
        title="Reset feed link"
        isOpen={confirming === 'reset'}
        onOpenChange={closeDialog}
        onConfirm={() => create.mutate()}
        confirmLabel="Reset link"
        pendingLabel="Resetting…"
        pending={create.isPending}
        error={create.error}
      >
        <p>The current link stops working at once. Every calendar subscribed to it has to be given the new one.</p>
      </ConfirmDialog>
      <ConfirmDialog
        title="Turn off calendar feed"
        isOpen={confirming === 'off'}
        onOpenChange={closeDialog}
        onConfirm={() => turnOff.mutate()}
        confirmLabel="Turn off"
        pendingLabel="Turning off…"
        pending={turnOff.isPending}
        error={turnOff.error}
      >
        <p>The link stops working at once, and subscribed calendars stop updating. You can turn the feed on again later, with a new link.</p>
      </ConfirmDialog>
    </section>
  )
}

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <li>
      <span className="label">{label}</span>
      <span>{children}</span>
    </li>
  )
}
