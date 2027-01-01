import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useRouteContext } from '@tanstack/react-router'
import { useEffect, useRef, useState } from 'react'
import type { ContactRead } from '../api/types'
import { channelState, contactQuery } from '../contacts'
import { googleStatusQuery, invalidateAfterMail, mailFailureQuery, sendContactMail } from '../googleSync'
import { Button } from './ui/Button'
import { Modal } from './ui/Modal'
import { Select } from './ui/Select'
import { TextField } from './ui/TextField'

const addressesOf = (contact: ContactRead) => [contact.email, contact.email_secondary].filter((a): a is string => !!a)

// "Write email" (backend/app/mail_sending.py), offered only when sending is on
// and this contact may be written to. The server checks both again.
export function WriteEmail({ contact, dealId }: { contact: ContactRead; dealId?: string }) {
  const { api } = useRouteContext({ from: '/_authed' })
  const { data: google } = useQuery(googleStatusQuery(api))
  const [isOpen, setOpen] = useState(false)

  const offered =
    !!google?.mail_sending &&
    !contact.archived_at &&
    addressesOf(contact).length > 0 &&
    channelState(contact).emailAllowed

  return (
    <>
      {offered && (
        <Button variant="quiet" onPress={() => setOpen(true)}>
          Write email
        </Button>
      )}
      {/* Stays mounted, so a draft outlives closing the dialog. One draft per
          contact and deal: the page is reused from one record to the next. */}
      <ComposeMailDialog
        key={`${contact.id}:${dealId ?? ''}`}
        contact={contact}
        dealId={dealId}
        from={google?.email ?? ''}
        isOpen={isOpen}
        onOpenChange={setOpen}
      />
    </>
  )
}

// The deal page's button: the mail goes to the deal's contact.
export function WriteDealEmail({ contactId, dealId }: { contactId: string; dealId: string }) {
  const { api } = useRouteContext({ from: '/_authed' })
  const { data: contact } = useQuery(contactQuery(api, contactId))
  return contact ? <WriteEmail contact={contact} dealId={dealId} /> : null
}

export function ComposeMailDialog({
  contact,
  dealId,
  from,
  isOpen,
  onOpenChange,
}: {
  contact: ContactRead
  dealId?: string
  // The connected Google address.
  from: string
  isOpen: boolean
  onOpenChange: (isOpen: boolean) => void
}) {
  const { api } = useRouteContext({ from: '/_authed' })
  const queryClient = useQueryClient()
  const [chosen, setChosen] = useState('')
  const [subject, setSubject] = useState('')
  const [text, setText] = useState('')
  const [days, setDays] = useState('10')

  const addresses = addressesOf(contact)
  const to = addresses.includes(chosen) ? chosen : (addresses[0] ?? '')
  const followUp = days.trim() === '' ? null : Number(days)
  const daysValid = followUp === null || (Number.isInteger(followUp) && followUp >= 1 && followUp <= 365)

  // Whether the dialog, and an error in it, is there to be seen.
  const shown = useRef(isOpen)
  useEffect(() => {
    shown.current = isOpen
    return () => {
      shown.current = false
    }
  }, [isOpen])

  // An error stays with the draft until the next try: "check the Sent folder"
  // must not be lost by closing the dialog.
  const send = useMutation({
    mutationFn: () =>
      sendContactMail(api, contact.id, { to, subject, text, deal_id: dealId, follow_up_days: followUp }),
    onMutate: () => {
      // The next try replaces the report of the last one.
      queryClient.setQueryData(mailFailureQuery.queryKey, (failure) =>
        failure?.contactId === contact.id ? null : failure,
      )
    },
    // Here rather than on mutate(): this still runs once the page was left.
    onError: (error) => {
      if (shown.current) return
      queryClient.setQueryData(mailFailureQuery.queryKey, {
        contactId: contact.id,
        contactName: contact.name,
        subject,
        message: error.message,
      })
    },
    onSuccess: async () => {
      setSubject('')
      setText('')
      setDays('10')
      onOpenChange(false)
      await invalidateAfterMail(queryClient)
    },
  })

  // The focused Send button is disabled while sending, which drops focus out of
  // the dialog and leaves Escape dead. After a failure it goes to the error.
  const errorRef = useRef<HTMLParagraphElement>(null)
  useEffect(() => {
    if (send.error) errorRef.current?.focus()
  }, [send.error])

  return (
    <Modal title={`Write to ${contact.name}`} isOpen={isOpen} onOpenChange={onOpenChange}>
      <TextField label="From" value={from} isReadOnly />
      {addresses.length > 1 ? (
        <Select
          label="To"
          options={addresses.map((a) => ({ value: a, label: a }))}
          value={to}
          onChange={setChosen}
        />
      ) : (
        <TextField label="To" value={to} isReadOnly />
      )}
      <TextField label="Subject" value={subject} onChange={setSubject} maxLength={255} isReadOnly={send.isPending} />
      <TextField
        label="Text"
        value={text}
        onChange={setText}
        rows={10}
        maxLength={50_000}
        isReadOnly={send.isPending}
      />
      <TextField
        label="Follow up after (days)"
        value={days}
        onChange={setDays}
        inputMode="numeric"
        description="Files a task to follow up. Leave empty for none."
        isInvalid={!daysValid}
        errorMessage={daysValid ? undefined : 'Between 1 and 365 days.'}
        isReadOnly={send.isPending}
      />
      {send.error && (
        <p className="form-error" role="alert" ref={errorRef} tabIndex={-1}>
          {send.error.message}
        </p>
      )}
      {send.isPending && <p>Sending continues if you close this.</p>}
      <div className="form-actions">
        <Button variant="quiet" onPress={() => onOpenChange(false)}>
          {/* Not "Cancel" while sending: the mail cannot be called back. */}
          {send.isPending ? 'Close' : 'Cancel'}
        </Button>
        <Button
          onPress={() => send.mutate()}
          isDisabled={send.isPending || !to || !subject.trim() || !text.trim() || !daysValid}
        >
          {send.isPending ? 'Sending…' : 'Send'}
        </Button>
      </div>
    </Modal>
  )
}
