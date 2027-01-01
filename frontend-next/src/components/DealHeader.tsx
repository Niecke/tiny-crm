import { Link } from '@tanstack/react-router'
import type { DealRead } from '../api/types'
import { canStartProject, type DealSearch, stageLabel, stageTone } from '../deals'
import type { Archiving } from '../useArchive'
import { ArchiveButton } from './Archive'
import { WriteDealEmail } from './ComposeMailDialog'

// The deal page's title, stage and organization, and what can be done with the
// deal. `filters` are the list's, carried along so the way back keeps them.
export function DealHeader({ deal: d, filters, archiving }: { deal: DealRead; filters: DealSearch; archiving: Archiving }) {
  return (
    <header className="page-header page-header-row">
      <div className="page-header">
        <h1>{d.title}</h1>
        <p>
          <span className="badge" data-tone={stageTone(d.stage)}>
            {stageLabel(d.stage)}
          </span>
          {d.organization_id && (
            <>
              {' '}
              <Link to="/organizations/$organizationId" params={{ organizationId: d.organization_id }}>
                {d.organization_name}
              </Link>
            </>
          )}
        </p>
      </div>
      {!d.archived_at && (
        <div className="header-actions">
          {!d.anonymized_at && d.contact_id && <WriteDealEmail contactId={d.contact_id} dealId={d.id} />}
          <ArchiveButton archiving={archiving} />
          {/* Won or running: open the project it pays for, already linked. */}
          {canStartProject(d) && (
            <Link to="/projects/new" search={{ deal_id: d.id, name: d.title }} className="button button-quiet">
              Start project
            </Link>
          )}
          {!d.anonymized_at && (
            <Link to="/deals/$dealId/edit" params={{ dealId: d.id }} search={filters} className="button button-quiet">
              Edit
            </Link>
          )}
        </div>
      )}
    </header>
  )
}
