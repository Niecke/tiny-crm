import { useQuery } from '@tanstack/react-query'
import { Link, useRouteContext } from '@tanstack/react-router'
import type { ContactRead } from '../../api/types'
import { channelState, freelancerAnswer, labelOf, lifecycleOptions, relationOptions, sourceOptions } from '../../contacts'
import { formatDay, today } from '../../format'
import { tagTone } from '../../googleSync'
import { intervalText } from '../../keepInTouch'
import { organizationQuery } from '../../organizations'
import { EmailLink } from '../EmailLink'
import { Fact, Facts } from '../RecordPage'
import { RetentionFact } from '../RetentionFact'
import type { ContactFilters } from './ContactHeader'

// Only http(s) is passed through, so the field cannot become a javascript: link.
const safeUrl = (url: string) => (/^https?:\/\//i.test(url) ? url : `https://${url}`)

export function ContactFacts({ contact: c, filters }: { contact: ContactRead; filters: ContactFilters }) {
  const { api } = useRouteContext({ from: '/_authed' })
  const freelancers = freelancerAnswer(c.works_with_freelancers)
  const channel = channelState(c)
  // A snooze that has run out is over: the contact is on the list again.
  const snoozedUntil =
    c.keep_in_touch_snoozed_until && c.keep_in_touch_snoozed_until > today()
      ? c.keep_in_touch_snoozed_until
      : null
  const address = [c.street, [c.postal_code, c.city].filter(Boolean).join(' '), c.country]
    .filter(Boolean)
    .join('\n')
  // An organization marked "do not contact" blocks its people too, and the
  // contact does not carry that flag itself.
  const organization = useQuery({
    ...organizationQuery(api, c.organization_id ?? ''),
    enabled: !!c.organization_id,
  })
  const organizationBlocked = !!organization.data?.do_not_contact
  // An archived record cannot be edited, so it offers no way to set the basis.
  // The link also waits until the organization is known.
  const basisLink = c.archived_at || (c.organization_id && !organization.data) ? undefined : (
    <Link to="/contacts/$contactId/edit" params={{ contactId: c.id }} search={filters} hash="first-contact">
      Set the contact basis
    </Link>
  )

  return (
    <Facts
      before={
        // Status, type and the freelancer answer come first: they are read
        // before anything else.
        <div className="chips">
          {c.lifecycle_status && (
            <span className="badge" data-tone="accent">
              {labelOf(lifecycleOptions, c.lifecycle_status)}
            </span>
          )}
          {c.relation_type && <span className="badge">{labelOf(relationOptions, c.relation_type)}</span>}
          <span className="badge" data-tone={freelancers.tone}>
            {freelancers.label}
          </span>
          {/* May I write to them at all (#125), before any address is read. */}
          <span className="badge" data-tone={channel.tone}>
            {channel.label}
          </span>
        </div>
      }
    >
      {c.email && (
        <Fact label="Email">
          <EmailLink
            email={c.email}
            channel={c}
            basisLink={basisLink}
            organizationBlocked={organizationBlocked}
          />
        </Fact>
      )}
      {c.email_secondary && (
        <Fact label="Second email">
          <EmailLink
            email={c.email_secondary}
            channel={c}
            basisLink={basisLink}
            organizationBlocked={organizationBlocked}
          />
        </Fact>
      )}
      {c.phone && (
        <Fact label="Phone">
          <a href={`tel:${c.phone}`}>{c.phone}</a>
        </Fact>
      )}
      {c.phone_secondary && (
        <Fact label="Second phone">
          <a href={`tel:${c.phone_secondary}`}>{c.phone_secondary}</a>
        </Fact>
      )}
      {c.consent_since && <Fact label="Consent since">{formatDay(c.consent_since)}</Fact>}
      {c.consent_source && <Fact label="Consent source">{c.consent_source}</Fact>}
      <RetentionFact api={api} kind="contact" id={c.id} />
      {c.website && (
        <Fact label="Website">
          <a href={safeUrl(c.website)} target="_blank" rel="noreferrer">
            {c.website}
          </a>
        </Fact>
      )}
      {address && <Fact label="Address">{address}</Fact>}
      {c.known_day_rate && (
        <Fact label="Known day rate">
          {c.known_day_rate} {c.rate_currency}
        </Fact>
      )}
      {(c.keep_in_touch_days != null || snoozedUntil) && (
        <Fact label="Keep in touch">
          {intervalText(c.keep_in_touch_days)}
          {snoozedUntil && ` · snoozed until ${formatDay(snoozedUntil)}`}
        </Fact>
      )}
      {c.source && <Fact label="Source">{labelOf(sourceOptions, c.source)}</Fact>}
      {c.preferred_language && <Fact label="Preferred language">{c.preferred_language}</Fact>}
      {c.birthday && <Fact label="Birthday">{formatDay(c.birthday)}</Fact>}
      {c.tags.length > 0 && (
        <Fact label="Tags">
          <span className="chips">
            {c.tags.map((t) => (
              <span key={t} className="badge" data-tone={tagTone(t)}>
                {t}
              </span>
            ))}
          </span>
        </Fact>
      )}
    </Facts>
  )
}