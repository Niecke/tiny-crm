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
  organizationBlocked,
}: {
  email: string
  channel: { first_contact_basis?: string | null; do_not_contact?: boolean | null }
  className?: string
  // Offered only when a missing basis is what blocks the address.
  basisLink?: ReactNode
  // The record's organization is marked "do not contact": no basis recorded on
  // the record would help, so the explanation says that instead.
  organizationBlocked?: boolean
}) {
  const state = channelState(channel)
  if (state.emailAllowed) {
    return (
      <a className={className} href={`mailto:${email}`}>
        {email}
      </a>
    )
  }
  const doNotContact = channel.do_not_contact || organizationBlocked
  const explanation = channel.do_not_contact
    ? 'Marked “Do not contact”. This overrides every basis.'
    : organizationBlocked
      ? 'The organization is marked “Do not contact”. This overrides every basis.'
      : 'No contact basis is recorded, so this address is not a link. Record why you may write to them, or use post or meet in person.'
  return (
    <span className={['email-blocked', className].filter(Boolean).join(' ')} title={explanation}>
      <DialogTrigger>
        <Button className="email-blocked-address">{email}</Button>
        <Popover className="popover email-popover" placement="bottom start">
          <Dialog className="email-dialog" aria-label={`Why ${email} is not a link`}>
            <p>{explanation}</p>
            {!doNotContact && basisLink}
          </Dialog>
        </Popover>
      </DialogTrigger>
      <span className="email-blocked-reason" data-tone={state.tone}>
        {state.reason}
      </span>
    </span>
  )
}
