import { Link, useNavigate, useRouteContext } from '@tanstack/react-router'
import { useState } from 'react'
import type { ContactRead } from '../../api/types'
import { archiveContact, contactQuery, deleteContact, exportContactVcard, restoreContact } from '../../contacts'
import type { FileRoutesById } from '../../routeTree.gen'
import { useArchive } from '../../useArchive'
import { ArchiveButton, ArchivedNotice } from '../Archive'
import { WriteEmail } from '../ComposeMailDialog'
import { MergeContactButton } from '../MergeContact'
import { ResearchButton, ResearchStatus } from '../ResearchButton'
import { Button } from '../ui/Button'

// What the list was filtered by, carried along so that every way back keeps it.
export type ContactFilters = Omit<FileRoutesById['/_authed/contacts/$contactId/']['types']['fullSearchSchema'], 'tab'>

export function ContactHeader({ contact: c, filters }: { contact: ContactRead; filters: ContactFilters }) {
  const { api } = useRouteContext({ from: '/_authed' })
  const navigate = useNavigate()
  const [exportError, setExportError] = useState<string | null>(null)

  const handleExport = async (name: string) => {
    setExportError(null)
    try {
      await exportContactVcard(api, c.id, `${name}.vcf`)
    } catch (err: unknown) {
      setExportError(err instanceof Error ? err.message : 'Export failed')
    }
  }

  const archiving = useArchive({
    queryKey: contactQuery(api, c.id).queryKey,
    archive: () => archiveContact(api, c.id),
    restore: () => restoreContact(api, c.id),
    remove: () => deleteContact(api, c.id),
    leave: () => navigate({ to: '/contacts', search: filters, replace: true }),
  })

  return (
    <>
      <ArchivedNotice record={c} noun="contact" name={c.name} archiving={archiving}>
        Their tasks, deals, interactions and documents are kept, with no contact on them.
      </ArchivedNotice>

      <header className="page-header page-header-row">
        <div className="page-header">
          <h1>{c.name}</h1>
          {(c.job_title || c.organization_id) && (
            <p>
              {c.job_title}
              {c.job_title && c.organization_id && ' · '}
              {c.organization_id && (
                <Link to="/organizations/$organizationId" params={{ organizationId: c.organization_id }}>
                  {c.organization_name}
                </Link>
              )}
            </p>
          )}
        </div>
        {!c.archived_at && (
          <div className="header-actions">
            <WriteEmail contact={c} />
            {/* Records a mail already written, so not gated like mailto: (#125). */}
            <Link to="/interactions/new" search={{ contactId: c.id, log: 'email' }} className="button button-quiet">
              Log this email
            </Link>
            <Button
              variant="quiet"
              onPress={() => void handleExport(c.name)}
            >
              Export vCard
            </Button>
            <ResearchButton targetType="contact" targetId={c.id} />
            <MergeContactButton survivor={c} />
            <ArchiveButton archiving={archiving} />
            <Link
              to="/contacts/$contactId/edit"
              params={{ contactId: c.id }}
              search={filters}
              className="button button-quiet"
            >
              Edit
            </Link>
          </div>
        )}
      </header>

      {!c.archived_at && <ResearchStatus targetType="contact" targetId={c.id} />}

      {exportError && <p className="form-error">{exportError}</p>}
    </>
  )
}
