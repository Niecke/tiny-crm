import { useQuery } from '@tanstack/react-query'
import { createFileRoute, Link } from '@tanstack/react-router'
import { type ReactNode, useState } from 'react'
import { Tab, TabList, TabPanel, Tabs } from 'react-aria-components'
import { z } from 'zod'
import { ApiError } from '../../../../api/client'
import type { OrganizationRead } from '../../../../api/types'
import { ArchiveButton, ArchivedNotice } from '../../../../components/Archive'
import { LinkedNotes } from '../../../../components/LinkedNotes'
import { LinkedProfiles } from '../../../../components/LinkedProfiles'
import { ResearchButton, ResearchStatus } from '../../../../components/ResearchButton'
import { useArchive } from '../../../../useArchive'
import { EmailLink } from '../../../../components/EmailLink'
import { Fact, Facts, Notes, ProfileMain, Rows } from '../../../../components/RecordPage'
import { RetentionFact } from '../../../../components/RetentionFact'
import type { Api } from '../../../../api/client'
import { channelState } from '../../../../contacts'
import { formatDay } from '../../../../format'
import { useSelectedTabInView } from '../../../../useSelectedTabInView'
import {
  archiveOrganization,
  deleteOrganization,
  orgContactsQuery,
  organizationQuery,
  restoreOrganization,
} from '../../../../organizations'
import { DocumentRows } from '../../../../components/DocumentRows'
import { linkedDocumentsQuery } from '../../../../documents'
import { InteractionList } from '../../../../components/InteractionList'
import { linkedInteractionsQuery, useToggleHappened } from '../../../../interactions'
import { linkedNotesQuery } from '../../../../notes'

const tabs = ['contacts', 'interactions', 'documents', 'notes'] as const
type TabId = (typeof tabs)[number]

// The open tab is part of the URL, so a reload or a shared link lands on it.
// Contacts is the default and is left out of the URL.
const searchSchema = z.object({
  tab: z.enum(tabs).optional().catch(undefined),
})

export const Route = createFileRoute('/_authed/organizations/$organizationId/')({
  validateSearch: searchSchema,
  component: OrganizationDetail,
})

function OrganizationDetail() {
  const { api } = Route.useRouteContext()
  const { organizationId } = Route.useParams()
  // The list's own search and its archive switch ride along, for the way back.
  const { tab = 'contacts', ...filters } = Route.useSearch()
  const navigate = Route.useNavigate()
  const org = useQuery(organizationQuery(api, organizationId))
  // All of them load up front: each tab label shows its count, and switching
  // tabs should not wait on a request.
  const contacts = useQuery(orgContactsQuery(api, organizationId))
  const interactions = useQuery(linkedInteractionsQuery(api, { organization_id: organizationId }))
  const { toggle: toggleInteraction, pendingId: pendingInteraction, error: toggleInteractionError } = useToggleHappened(api)
  const documents = useQuery(linkedDocumentsQuery(api, { organization_id: organizationId }))

  const notes = useQuery(linkedNotesQuery(api, { organization_id: organizationId }))

  // Fixed when the page opens: whether an entry is still planned should not
  // flip on an unrelated re-render.
  const [now] = useState(() => Date.now())

  const tabsRef = useSelectedTabInView(tab, org.isSuccess)

  const archiving = useArchive({
    queryKey: organizationQuery(api, organizationId).queryKey,
    archive: () => archiveOrganization(api, organizationId),
    restore: () => restoreOrganization(api, organizationId),
    remove: () => deleteOrganization(api, organizationId),
    leave: () => navigate({ to: '/organizations', search: filters, replace: true }),
  })

  if (org.isPending || org.error) {
    return (
      <div className="page">
        <Link to="/organizations" search={filters} className="back-link">
          ← Organizations
        </Link>
        {org.isPending ? (
          <p className="muted">Loading…</p>
        ) : (
          <p className="form-error">
            {org.error instanceof ApiError && org.error.status === 404
              ? 'This organization does not exist, or was deleted.'
              : org.error.message}
          </p>
        )}
      </div>
    )
  }

  const o = org.data
  const counts: Record<TabId, number | undefined> = {
    contacts: contacts.data?.total,
    interactions: interactions.data?.total,
    documents: documents.data?.total,
    notes: notes.data?.total,
  }

  return (
    <div className="page page-record">
      <Link to="/organizations" search={filters} className="back-link">
        ← Organizations
      </Link>

      <ArchivedNotice record={o} noun="organization" name={o.name} archiving={archiving}>
        Its people, deals and watches are kept, with no organization on them.
      </ArchivedNotice>

      <header className="page-header page-header-row">
        <div className="page-header">
          <h1>{o.name}</h1>
          {(o.industry || o.domain) && <p>{[o.industry, o.domain].filter(Boolean).join(' · ')}</p>}
        </div>
        {!o.archived_at && (
          <div className="header-actions">
            <ResearchButton targetType="organization" targetId={organizationId} />
            <ArchiveButton archiving={archiving} />
            <Link
              to="/organizations/$organizationId/edit"
              params={{ organizationId }}
              search={filters}
              className="button button-quiet"
            >
              Edit
            </Link>
          </div>
        )}
      </header>

      {!o.archived_at && <ResearchStatus targetType="organization" targetId={organizationId} />}

      <div className="profile">
        <ProfileMain>
          <OrgFacts
            api={api}
            org={o}
            basisLink={
              !o.archived_at && (
                <Link
                  to="/organizations/$organizationId/edit"
                  params={{ organizationId }}
                  search={filters}
                  hash="first-contact"
                >
                  Set the contact basis
                </Link>
              )
            }
          />
          {o.notes && <Notes>{o.notes}</Notes>}
          <LinkedProfiles link={{ organization_id: organizationId }} />
        </ProfileMain>

        {/* React Aria's Tabs: arrow keys move between tabs, and the tablist /
            tabpanel roles and their links are set up for screen readers. The
            selection is the ?tab= search param, so it survives a reload. */}
        <Tabs
          className="panel"
          selectedKey={tab}
          onSelectionChange={(key) => {
            const next = tabs.find((t) => t === key) ?? 'contacts'
            void navigate({ search: { ...filters, tab: next === 'contacts' ? undefined : next }, replace: true })
          }}
        >
          <TabList className="tabs" aria-label="Linked records" ref={tabsRef}>
            {tabs.map((t) => (
              <Tab key={t} id={t} className="tab">
                {t[0].toUpperCase() + t.slice(1)}
                {counts[t] !== undefined && <span className="tab-count">{counts[t]}</span>}
              </Tab>
            ))}
          </TabList>

          <TabPanel id="contacts" className="panel-body">
            <div className="tab-toolbar">
              <Link
                to="/contacts/new"
                search={{ organizationId, organizationName: o.name }}
                className="button button-quiet"
              >
                Add contact
              </Link>
            </div>
            <Rows query={contacts} empty="No contacts at this organization.">
              {(c) => (
                <li key={c.id}>
                  <span className="row-main">
                    <Link to="/contacts/$contactId" params={{ contactId: c.id }} className="row-link">
                      {c.name}
                    </Link>
                    {c.job_title && <span className="row-meta">{c.job_title}</span>}
                  </span>
                  {c.email && (
                    <EmailLink
                      className="row-side"
                      email={c.email}
                      channel={c}
                      basisLink={
                        // A basis would not unblock anyone at an organization
                        // that is not to be contacted.
                        !c.archived_at &&
                        !o.do_not_contact && (
                          <Link to="/contacts/$contactId/edit" params={{ contactId: c.id }} hash="first-contact">
                            Set the contact basis
                          </Link>
                        )
                      }
                    />
                  )}
                </li>
              )}
            </Rows>
          </TabPanel>

          <TabPanel id="interactions" className="panel-body">
            <div className="tab-toolbar">
              <Link to="/interactions/new" search={{ organizationId }} className="button button-quiet">
                Log interaction
              </Link>
            </div>
            {toggleInteractionError && (
              <p className="form-error" role="alert">
                Could not update the interaction: {toggleInteractionError.message}
              </p>
            )}
            {interactions.isPending ? (
              <p className="muted">Loading…</p>
            ) : interactions.error ? (
              <p className="form-error">{interactions.error.message}</p>
            ) : interactions.data.items.length === 0 ? (
              <p className="muted">Nothing logged yet.</p>
            ) : (
              <>
                <InteractionList
                  items={interactions.data.items}
                  onToggle={toggleInteraction}
                  pendingId={pendingInteraction}
                  now={now}
                  compact
                />
                {interactions.data.total > interactions.data.items.length && (
                  <p className="muted small">
                    {interactions.data.total - interactions.data.items.length} older not shown.
                  </p>
                )}
              </>
            )}
          </TabPanel>

          <TabPanel id="documents" className="panel-body">
            <div className="tab-toolbar">
              <Link to="/documents/new" search={{ organizationId }} className="button button-quiet">
                Upload document
              </Link>
            </div>
            {documents.isPending ? (
              <p className="muted">Loading…</p>
            ) : documents.error ? (
              <p className="form-error">{documents.error.message}</p>
            ) : documents.data.items.length === 0 ? (
              <p className="muted">Nothing filed here yet.</p>
            ) : (
              <>
                <DocumentRows items={documents.data.items} />
                {documents.data.total > documents.data.items.length && (
                  <p className="muted small">{documents.data.total - documents.data.items.length} more not shown.</p>
                )}
              </>
            )}
          </TabPanel>

          <TabPanel id="notes" className="panel-body">
            <LinkedNotes key={organizationId} link={{ organization: { id: organizationId, name: o.name } }} />
          </TabPanel>
        </Tabs>
      </div>
    </div>
  )
}

// Only http(s) is passed through, so the field cannot become a javascript: link.
function OrgFacts({ api, org, basisLink }: { api: Api; org: OrganizationRead; basisLink: ReactNode }) {
  const { domain, email, phone, address } = org
  const channel = channelState(org)
  // Stored as a bare domain, but an older record may hold a full URL.
  const website = domain && (/^https?:\/\//i.test(domain) ? domain : `https://${domain}`)

  return (
    <Facts
      before={
        // The shared mailbox is no free target either (#125).
        <div className="chips">
          <span className="badge" data-tone={channel.tone}>
            {channel.label}
          </span>
        </div>
      }
    >
      {website && (
        <Fact label="Website">
          <a href={website} target="_blank" rel="noreferrer">
            {domain}
          </a>
        </Fact>
      )}
      {email && (
        <Fact label="Email">
          <EmailLink email={email} channel={org} basisLink={basisLink} />
        </Fact>
      )}
      {phone && (
        <Fact label="Phone">
          <a href={`tel:${phone}`}>{phone}</a>
        </Fact>
      )}
      {address && <Fact label="Address">{address}</Fact>}
      {org.consent_since && <Fact label="Consent since">{formatDay(org.consent_since)}</Fact>}
      {org.consent_source && <Fact label="Consent source">{org.consent_source}</Fact>}
      <RetentionFact api={api} kind="organization" id={org.id} />
    </Facts>
  )
}
