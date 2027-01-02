import { useQuery } from '@tanstack/react-query'
import { createFileRoute, Link } from '@tanstack/react-router'
import { z } from 'zod'
import { ApiError } from '../../../../api/client'
import { ContactFacts } from '../../../../components/contact/ContactFacts'
import { ContactHeader } from '../../../../components/contact/ContactHeader'
import { ContactTabs } from '../../../../components/contact/ContactTabs'
import { LinkedProfiles } from '../../../../components/LinkedProfiles'
import { Notes, ProfileMain } from '../../../../components/RecordPage'
import { contactQuery, contactTabs } from '../../../../contacts'

// The open tab is part of the URL; Timeline is the default and is left out.
const searchSchema = z.object({
  tab: z.enum(contactTabs).optional().catch(undefined),
})

export const Route = createFileRoute('/_authed/contacts/$contactId/')({
  validateSearch: searchSchema,
  component: ContactDetail,
})

function ContactDetail() {
  const { api } = Route.useRouteContext()
  const { contactId } = Route.useParams()
  const { tab = 'timeline', ...filters } = Route.useSearch()
  const contact = useQuery(contactQuery(api, contactId))

  const back = (
    <Link to="/contacts" search={filters} className="back-link">
      ← Contacts
    </Link>
  )

  if (contact.isPending || contact.error) {
    return (
      <div className="page">
        {back}
        {contact.isPending ? (
          <p className="muted">Loading…</p>
        ) : (
          <p className="form-error">
            {contact.error instanceof ApiError && contact.error.status === 404
              ? 'This contact does not exist, or was deleted.'
              : contact.error.message}
          </p>
        )}
      </div>
    )
  }

  const c = contact.data

  return (
    <div className="page page-record">
      {back}

      <ContactHeader contact={c} filters={filters} />

      <div className="profile">
        <ProfileMain>
          <ContactFacts contact={c} filters={filters} />
          {c.notes && <Notes>{c.notes}</Notes>}
          <LinkedProfiles link={{ contact_id: contactId }} />
        </ProfileMain>

        <ContactTabs contact={c} tab={tab} filters={filters} />
      </div>
    </div>
  )
}
