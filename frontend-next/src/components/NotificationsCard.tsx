import { useQuery } from '@tanstack/react-query'
import type { Api } from '../api/client'
import { meQuery } from '../auth'
import { CHANNELS, sendNowError, type SendNowKind, useSendNow, useSetPreferences } from '../notifications'
import { useScrollToHash } from '../useScrollToHash'
import { Button } from './ui/Button'
import { Checkbox } from './ui/Checkbox'
import { Segmented } from './ui/Segmented'

// The account page's Notifications panel (#550): where the weekday briefing
// goes, and whether it and the Monday outreach digest are sent at all. Every
// change saves at once; both mails carry a link here (`/account#notifications`)
// to change or stop them.
export function NotificationsCard({ api }: { api: Api }) {
  const { data: me } = useQuery(meQuery(api))
  const save = useSetPreferences(api)
  useScrollToHash('notifications', me !== undefined)
  if (!me) return null

  return (
    <section id="notifications" className="panel notifications">
      <div className="panel-header">
        <h2>Notifications</h2>
      </div>
      <div className="panel-body">
        <div className="notification-row">
          <Checkbox
            isSelected={me.briefing_enabled}
            onChange={(briefing_enabled) => save.mutate({ briefing_enabled })}
            description="Weekdays at 07:00: what is due, what slipped and what to sweep."
          >
            Morning briefing
          </Checkbox>
          {/* Disabled while off: the choice of channel means nothing then. */}
          <Segmented
            label="Briefing channel"
            options={CHANNELS}
            value={me.briefing_channel}
            isDisabled={!me.briefing_enabled}
            onChange={(briefing_channel) => save.mutate({ briefing_channel })}
          />
          <SendNow api={api} kind="briefing" />
        </div>

        <div className="notification-row">
          <Checkbox
            isSelected={me.weekly_digest_enabled}
            onChange={(weekly_digest_enabled) => save.mutate({ weekly_digest_enabled })}
            description={`Mondays, by mail to ${me.email}`}
          >
            Weekly outreach digest
          </Checkbox>
          <SendNow api={api} kind="digest" />
        </div>

        {save.error && (
          <p className="form-error" role="alert">
            {save.error.message}
          </p>
        )}
      </div>
    </section>
  )
}

// "Send now" works whether or not the schedule or the switch above is on. It
// queues the send: "Queued" means the worker has it, and a failure after that
// is a failed job on the System page.
function SendNow({ api, kind }: { api: Api; kind: SendNowKind }) {
  const send = useSendNow(api, kind)
  const what = kind === 'briefing' ? 'briefing' : 'digest'

  return (
    <div className="send-now">
      <Button variant="quiet" isDisabled={send.isPending} onPress={() => send.mutate()}>
        Send {what} now
      </Button>
      {send.isSuccess && (
        <span role="status" className="muted">
          Queued
        </span>
      )}
      {send.error && (
        <span role="alert" className="form-error">
          {sendNowError(send.error)}
        </span>
      )}
    </div>
  )
}
