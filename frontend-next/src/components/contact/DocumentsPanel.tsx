import { useQuery } from '@tanstack/react-query'
import { Link, useRouteContext } from '@tanstack/react-router'
import { linkedDocumentsQuery } from '../../documents'
import { DocumentRows } from '../DocumentRows'

export function DocumentsPanel({ contactId }: { contactId: string }) {
  const { api } = useRouteContext({ from: '/_authed' })
  const documents = useQuery(linkedDocumentsQuery(api, { contact_id: contactId }))

  return (
    <>
      <div className="tab-toolbar">
        <Link to="/documents/new" search={{ contactId }} className="button button-quiet">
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
    </>
  )
}
