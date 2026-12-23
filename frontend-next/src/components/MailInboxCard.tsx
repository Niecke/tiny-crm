import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useRouteContext } from '@tanstack/react-router'
import { type FormEvent, type ReactNode, useState } from 'react'
import { ApiError } from '../api/client'
import { formatDateTime, formatTimeAgo } from '../format'
import {
  createMailInbox,
  deleteMailInbox,
  MAX_SENDERS,
  type MailInboxStatus,
  mailInboxQuery,
  saveSenders,
} from '../mailInbox'
import { Button } from './ui/Button'
import { ConfirmDialog } from './ui/ConfirmDialog'

// The account page's email inbox card (backend/app/routers/mail_inbox.py):
// turn the private address on, replace it, or turn it off, name the other
// addresses mail is sent from, and set up Gmail forwarding for incoming mail,
// including Gmail's confirmation while the server still has it. As with the calendar feed, the address is
// shown only in the response that made it and kept here in state.
export function MailInboxCard() {
  const { api } = useRouteContext({ from: '/_authed' })
  const queryClient = useQueryClient()
  const { data: status, error, isPending, isFetching, refetch } = useQuery(mailInboxQuery(api))
  const [address, setAddress] = useState<string | null>(null)
  const [copied, setCopied] = useState(false)
  const [confirming, setConfirming] = useState<'replace' | 'off' | null>(null)
  const [sender, setSender] = useState('')

  const refresh = () => queryClient.invalidateQueries({ queryKey: mailInboxQuery(api).queryKey })

  const create = useMutation({
    mutationFn: () => createMailInbox(api),
    onSuccess: async (created) => {
      setAddress(created.address)
      setCopied(false)
      setConfirming(null)
      await refresh()
    },
  })
  const turnOff = useMutation({
    mutationFn: () => deleteMailInbox(api),
    onSuccess: async () => {
      setAddress(null)
      setConfirming(null)
      await refresh()
    },
  })
  const senders = useMutation({
    mutationFn: (list: string[]) => saveSenders(api, list),
    onSuccess: async () => {
      setSender('')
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

  function addSender(event: FormEvent) {
    event.preventDefault()
    if (status && sender.trim()) senders.mutate([...(status.senders ?? []), sender.trim()])
  }

  return (
    <section className="panel calendar-feed">
      <div className="panel-header">
        <h2>Email inbox</h2>
      </div>
      <div className="panel-body">
        <p>
          Put your private address in BCC when you write from your mail app, and the message is filed as an email
          interaction on every contact in To or Cc. Mail from your contacts can be filed too, by forwarding it from
          Gmail.
        </p>
        {isPending ? (
          <p className="muted">Loading…</p>
        ) : error ? (
          <p className="form-error">{error.message}</p>
        ) : !status.configured ? (
          <p className="muted">Receiving mail is not set up on this server.</p>
        ) : !status.enabled ? (
          <div className="form-actions">
            <Button onPress={() => create.mutate()} isDisabled={create.isPending}>
              {create.isPending ? 'Turning on…' : 'Turn on email inbox'}
            </Button>
          </div>
        ) : (
          <>
            {address && (
              <div>
                <p>
                  <strong>It is shown only once.</strong> Save it as a contact in your mail app.
                </p>
                <div className="calendar-feed-copy">
                  <input
                    className="input"
                    readOnly
                    value={address}
                    aria-label="Email inbox address"
                    onFocus={(event) => event.currentTarget.select()}
                  />
                  <Button variant="quiet" onPress={() => copy(address)}>
                    {copied ? 'Copied' : 'Copy'}
                  </Button>
                </div>
              </div>
            )}
            <ul className="rows">
              <Row label="Created">{status.created_at ? formatDateTime(status.created_at) : '—'}</Row>
              <Row label="Last used">
                {status.last_used_at ? (
                  <>
                    {formatDateTime(status.last_used_at)} <span className="muted">· {formatTimeAgo(status.last_used_at)}</span>
                  </>
                ) : (
                  <span className="muted">Never</span>
                )}
              </Row>
            </ul>
            <div>
              <h3>Other addresses I send from</h3>
              <p className="muted">
                Your account email always counts. Mail from these addresses is filed as sent, mail from a contact as
                received, and anything else is dropped.
              </p>
              <ul className="rows">
                {(status.senders ?? []).map((item) => (
                  <li key={item}>
                    <span>{item}</span>
                    <Button
                      variant="quiet"
                      aria-label={`Remove ${item}`}
                      isDisabled={senders.isPending}
                      onPress={() => senders.mutate((status.senders ?? []).filter((other) => other !== item))}
                    >
                      Remove
                    </Button>
                  </li>
                ))}
              </ul>
              {(status.senders ?? []).length < MAX_SENDERS && (
                <form className="calendar-feed-copy" onSubmit={addSender}>
                  <input
                    className="input"
                    type="email"
                    required
                    value={sender}
                    aria-label="Sender address"
                    onChange={(event) => setSender(event.target.value)}
                  />
                  <Button type="submit" variant="quiet" isDisabled={senders.isPending}>
                    Add
                  </Button>
                </form>
              )}
              {senders.isError && (
                <p className="form-error" role="alert">
                  {/* The server's rules are stricter than the browser's: me@gmail passes the input. */}
                  {senders.error instanceof ApiError && senders.error.status === 422
                    ? 'Enter a valid email address.'
                    : senders.error.message}
                </p>
              )}
            </div>
            <div>
              <h3>File incoming mail from Gmail</h3>
              <ol>
                <li>
                  In Gmail, open Settings → See all settings → Forwarding and POP/IMAP → Add a forwarding address, and
                  enter the inbox address.
                </li>
                <li>
                  Return here and confirm with the code or link shown below. Gmail's mail can take a moment to arrive.
                </li>
                <li>
                  In Gmail's search box, open the search options, enter your contacts' addresses or domains under From,
                  and choose Create filter → Forward it to → the inbox address.
                </li>
              </ol>
              <p className="muted">
                Use a filter instead of forwarding all mail: everything forwarded passes through Brevo, even if tinyCRM
                then drops it. The inbox address is shown only once; if you no longer have it, replace it first.
              </p>
            </div>
            {status.forwarding && <Confirmation forwarding={status.forwarding} />}
            <div className="form-actions">
              <Button variant="quiet" isDisabled={isFetching} onPress={() => refetch()}>
                {isFetching ? 'Checking…' : 'Check for confirmation'}
              </Button>
            </div>
            <p className="muted">
              Sent mail that matches no contact is under{' '}
              <Link to="/interactions" search={{ unlinked: true }}>
                Interactions → Unlinked
              </Link>
              .
            </p>
            <div className="form-actions">
              <Button variant="quiet" onPress={() => setConfirming('off')}>
                Turn off
              </Button>
              <Button variant="quiet" onPress={() => setConfirming('replace')}>
                Replace address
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
        title="Replace inbox address"
        isOpen={confirming === 'replace'}
        onOpenChange={closeDialog}
        onConfirm={() => create.mutate()}
        confirmLabel="Replace address"
        pendingLabel="Replacing…"
        pending={create.isPending}
        error={create.error}
      >
        <p>
          Mail to the current address is no longer filed. Change the contact in your mail app to the new one, and change
          or remove forwarding in Gmail.
        </p>
      </ConfirmDialog>
      <ConfirmDialog
        title="Turn off email inbox"
        isOpen={confirming === 'off'}
        onOpenChange={closeDialog}
        onConfirm={() => turnOff.mutate()}
        confirmLabel="Turn off"
        pendingLabel="Turning off…"
        pending={turnOff.isPending}
        error={turnOff.error}
      >
        <p>
          Mail to this address is no longer filed. Remove forwarding to it in Gmail too. You can turn the inbox on again
          later, with a new address.
        </p>
      </ConfirmDialog>
    </section>
  )
}

function Confirmation({ forwarding }: { forwarding: NonNullable<MailInboxStatus['forwarding']> }) {
  return (
    <div>
      <h3>Gmail asks to confirm forwarding</h3>
      <p className="muted">
        Received {formatDateTime(forwarding.received_at)}. Confirm only if you just added the address in Gmail.
      </p>
      {forwarding.code && (
        <p>
          Confirmation code: <code>{forwarding.code}</code>
        </p>
      )}
      {forwarding.link && (
        <p>
          <a href={forwarding.link} target="_blank" rel="noreferrer">
            Open confirmation in Gmail
          </a>
        </p>
      )}
    </div>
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
