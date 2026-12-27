import { useQuery } from '@tanstack/react-query'
import { Link } from '@tanstack/react-router'
import type { Api } from '../api/client'
import type { DealRead } from '../api/types'
import { linkedDocumentsQuery } from '../documents'
import { DocumentRows } from './DocumentRows'

// The deal page's "Documents" tab.
export function DealDocuments({ api, dealId, deal }: { api: Api; dealId: string; deal: DealRead }) {
  const documents = useQuery({ ...linkedDocumentsQuery(api, { deal_id: dealId }), refetchOnMount: false })

  return (
    <>
      <div className="tab-toolbar">
        <Link to="/documents/new" search={{ dealId: deal.id }} className="button button-quiet">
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
        <DocumentRows items={documents.data.items} />
      )}
    </>
  )
}
