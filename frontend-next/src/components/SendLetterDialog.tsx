import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useRouteContext } from '@tanstack/react-router'
import { useEffect, useState } from 'react'
import type { LetterRead } from '../api/types'
import { invalidateAfterSend, letterTitle, sendLetter } from '../letters'
import { Button } from './ui/Button'
import { DatePicker } from './ui/DatePicker'
import { Modal } from './ui/Modal'
import { TextField } from './ui/TextField'

// The browser's today, as YYYY-MM-DD.
const today = () => {
  const d = new Date()
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}

// "Mark as sent" (#535): freezes the letter, logs it as an outbound letter
// interaction and moves a draft deal to lead. The follow-up works as in the
// interaction form: a task this many days on, ten by default.
export function SendLetterDialog({
  letter,
  version,
  isOpen,
  onOpenChange,
  onSent,
}: {
  letter: LetterRead
  // The version the page was opened from, so a stale copy is refused.
  version: number | undefined
  isOpen: boolean
  onOpenChange: (isOpen: boolean) => void
  onSent: (letter: LetterRead) => void
}) {
  const { api } = useRouteContext({ from: '/_authed' })
  const queryClient = useQueryClient()
  const [sentOn, setSentOn] = useState(today)
  const [days, setDays] = useState('10')

  const followUp = days.trim() === '' ? null : Number(days)
  const daysValid = followUp === null || (Number.isInteger(followUp) && followUp >= 1 && followUp <= 365)

  const send = useMutation({
    mutationFn: () => sendLetter(api, letter.id, { sent_on: sentOn || undefined, follow_up_days: followUp, version }),
    onSuccess: async (sent) => {
      await invalidateAfterSend(queryClient)
      onSent(sent)
    },
  })

  // A fresh start each time the dialog opens.
  const [wasOpen, setWasOpen] = useState(isOpen)
  if (wasOpen !== isOpen) {
    setWasOpen(isOpen)
    if (isOpen) {
      setSentOn(today())
      setDays('10')
    }
  }
  // A failed send must not show again when the dialog is reopened.
  const { reset: resetSend } = send
  useEffect(() => {
    if (isOpen) resetSend()
  }, [isOpen, resetSend])

  return (
    <Modal title={`Mark “${letterTitle(letter)}” as sent`} isOpen={isOpen} onOpenChange={onOpenChange}>
      <p>
        The letter can no longer be changed. It is logged as a letter to {letter.recipient_company || 'the recipient'}
        {letter.deal_title ? ` on ${letter.deal_title}` : ''}, and a draft deal moves to lead.
      </p>
      <DatePicker label="Sent on" value={sentOn} onChange={setSentOn} maxValue={today()} />
      <TextField
        label="Follow up after (days)"
        value={days}
        onChange={setDays}
        inputMode="numeric"
        description="Files a task to follow up. Leave empty for none."
        isInvalid={!daysValid}
        errorMessage={daysValid ? undefined : 'Between 1 and 365 days.'}
      />
      {send.error && (
        <p className="form-error" role="alert">
          {send.error.message}
        </p>
      )}
      <div className="form-actions">
        <Button variant="quiet" onPress={() => onOpenChange(false)}>
          Cancel
        </Button>
        <Button onPress={() => send.mutate()} isDisabled={send.isPending || !daysValid || !sentOn}>
          {send.isPending ? 'Sending…' : 'Mark as sent'}
        </Button>
      </div>
    </Modal>
  )
}
