import type { ReactNode } from 'react'
import { Button, Dialog, DialogTrigger, Popover } from 'react-aria-components'
import { channelState } from '../contacts'

// An email address, as a mailto: link only when the recorded first-contact
// basis allows an unsolicited email (#125). Otherwise the address is still
// there to read, but not one click away, with the reason next to it — the
// point is that the decision is visible at the moment of writing. Pressing the
// address explains why, and `basisLink` leads to where the basis is recorded.
export function EmailLink({
  email,
  channel,
  className,
  basisLink,
}: {
  email: string
  channel: { first_contact_basis?: string | null; do_not_contact?: boolean | null }
  className?: string
  // Offered only when a missing basis is what blocks the address.
  basisLink?: ReactNode
}) {
  const state = channelState(channel)
  if (state.emailAllowed) {
    return (
      <a className={className} href={`mailto:${email}`}>
        {email}
      </a>
    )
  }
  const explanation = channel.do_not_contact
    ? 'Marked “Do not contact”. This overrides every basis.'
    : 'No contact basis is recorded, so this address is not a link. Record why you may write to them, or use post or meet in person.'
  return (
    <span className={['email-blocked', className].filter(Boolean).join(' ')} title={explanation}>
      <DialogTrigger>
        <Button className="email-blocked-address">{email}</Button>
        <Popover className="popover email-popover" placement="bottom start">
          <Dialog className="email-dialog" aria-label={`Why ${email} is not a link`}>
            <p>{explanation}</p>
            {!channel.do_not_contact && basisLink}
          </Dialog>
        </Popover>
      </DialogTrigger>
      <span className="email-blocked-reason" data-tone={state.tone}>
        {state.reason}
      </span>
    </span>
  )
}
