import { channelState } from '../contacts'

// An email address, as a mailto: link only when the recorded first-contact
// basis allows an unsolicited email (#125). Otherwise the address is still
// there to read, but not one click away, with the reason next to it — the
// point is that the decision is visible at the moment of writing.
export function EmailLink({
  email,
  channel,
  className,
}: {
  email: string
  channel: { first_contact_basis?: string | null; do_not_contact?: boolean | null }
  className?: string
}) {
  const state = channelState(channel)
  if (state.emailAllowed) {
    return (
      <a className={className} href={`mailto:${email}`}>
        {email}
      </a>
    )
  }
  return (
    <span className={['email-blocked', className].filter(Boolean).join(' ')}>
      <span aria-disabled="true" className="email-blocked-address">
        {email}
      </span>
      <span className="email-blocked-reason" data-tone={state.tone}>
        {state.reason}
      </span>
    </span>
  )
}
