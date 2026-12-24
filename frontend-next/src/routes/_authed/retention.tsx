import { useQuery } from '@tanstack/react-query'
import { createFileRoute, Link } from '@tanstack/react-router'
import { useState } from 'react'
import { z } from 'zod'
import type { RetentionEntry } from '../../api/types'
import { Button } from '../../components/ui/Button'
import { ConfirmDialog } from '../../components/ui/ConfirmDialog'
import { Pagination } from '../../components/ui/Pagination'
import { PAGE_SIZE } from '../../contacts'
import { formatDay } from '../../format'
import { isDeleting, removalText, retentionCountQuery, retentionQuery, useRetentionActions } from '../../retention'

const searchSchema = z.object({
  page: z.number().int().min(1).optional().catch(undefined),
})

export const Route = createFileRoute('/_authed/retention')({
  validateSearch: searchSchema,
  component: DataRetention,
})

// What the next deletion would remove, waiting for the operator to say yes.
function DataRetention() {
  const { api } = Route.useRouteContext()
  const { page = 1 } = Route.useSearch()
  const navigate = Route.useNavigate()
  const { data, error, isPending, isPlaceholderData } = useQuery(retentionQuery(api, page))
  // Across all pages. If it is out of date, "Delete all" is refused and the
  // list is asked again.
  const count = useQuery(retentionCountQuery(api))
  const waiting = count.data?.pending ?? 0
  const { approve, approveAll, keep } = useRetentionActions(api)
  const [deleting, setDeleting] = useState<RetentionEntry | null>(null)
  // The number the dialog was opened with: that is what gets approved.
  const [all, setAll] = useState<number | null>(null)

  const close = () => {
    setDeleting(null)
    setAll(null)
    approve.reset()
    approveAll.reset()
  }
  // Copies on other pages cannot be seen from here, so they are mentioned too.
  const someCopies = (data?.items.some((e) => e.paperless_copies > 0) ?? false) || (data?.total ?? 0) > PAGE_SIZE

  return (
    <div className="page page-retention">
      <header className="page-header">
        <h1>Data retention</h1>
        <p>Outreach data whose last contact is more than 2 years ago. Nothing is deleted until you approve it.</p>
      </header>

      {keep.error && (
        <p className="form-error" role="alert">
          {keep.error.message}
        </p>
      )}
      {approve.error && !deleting && (
        <p className="form-error" role="alert">
          {approve.error.message}
        </p>
      )}

      {isPending ? (
        <p className="muted">Loading…</p>
      ) : error ? (
        <p className="form-error">{error.message}</p>
      ) : data.total === 0 ? (
        <p className="today-clear">Nothing is due for deletion.</p>
      ) : (
        <>
          {waiting > 0 && (
            <div className="tab-toolbar">
              <Button className="button-danger" onPress={() => setAll(waiting)}>
                Delete all ({waiting})
              </Button>
            </div>
          )}
          <ul className="keep-in-touch-list" data-stale={isPlaceholderData || undefined}>
            {data.items.map((entry) => (
              <Entry
                key={entry.id}
                entry={entry}
                busy={approve.isPending || keep.isPending}
                onDelete={() => setDeleting(entry)}
                onRetry={() => approve.mutate(entry.id)}
                onKeep={() => keep.mutate(entry.id)}
              />
            ))}
          </ul>
          <Pagination
            page={page}
            pageSize={PAGE_SIZE}
            total={data.total}
            isStale={isPlaceholderData}
            onChange={(next) => void navigate({ search: { page: next > 1 ? next : undefined } })}
          />
        </>
      )}

      <ConfirmDialog
        title="Delete for good?"
        isOpen={deleting !== null}
        onOpenChange={(open) => {
          if (!open) close()
        }}
        onConfirm={() => {
          if (deleting) approve.mutate(deleting.id, { onSuccess: close })
        }}
        confirmLabel="Delete"
        pendingLabel="Deleting…"
        pending={approve.isPending}
        error={approve.error}
      >
        {deleting && (
          <>
            <p>
              {deleting.name}: {removalText(deleting)} This cannot be undone.
            </p>
            {deleting.paperless_copies > 0 && (
              <p>Copies in Paperless-ngx stay there; delete them by hand.</p>
            )}
          </>
        )}
      </ConfirmDialog>

      <ConfirmDialog
        title="Delete everything listed?"
        isOpen={all !== null}
        onOpenChange={(open) => {
          if (!open) close()
        }}
        onConfirm={() => {
          if (all !== null) approveAll.mutate(all, { onSuccess: close })
        }}
        confirmLabel="Delete all"
        pendingLabel="Deleting…"
        pending={approveAll.isPending}
        error={approveAll.error}
      >
        <p>
          {all === 1 ? '1 entry is' : `${all} entries are`} deleted or anonymized. This cannot be undone.
        </p>
        {someCopies && <p>Copies in Paperless-ngx stay there; delete them by hand.</p>}
      </ConfirmDialog>
    </div>
  )
}

function Entry({
  entry,
  busy,
  onDelete,
  onRetry,
  onKeep,
}: {
  entry: RetentionEntry
  busy: boolean
  onDelete: () => void
  onRetry: () => void
  onKeep: () => void
}) {
  return (
    <li className="keep-in-touch-row panel">
      <div className="keep-in-touch-main">
        <EntryLink entry={entry} />
        {entry.archived && <span className="badge">Archived</span>}
        <p className="muted small">Last contact {formatDay(entry.last_contact_on)}</p>
        <p className="small">{removalText(entry)}</p>
        {entry.error && <p className="form-error">{entry.error}</p>}
      </div>
      <div className="keep-in-touch-actions">
        {isDeleting(entry) ? (
          <span className="muted">Deleting…</span>
        ) : entry.error ? (
          <Button isDisabled={busy} onPress={onRetry}>
            Try again
          </Button>
        ) : (
          <>
            <Button className="button-danger" isDisabled={busy} onPress={onDelete}>
              Delete
            </Button>
            {/* A deal without anybody on it has nowhere to remember the answer. */}
            {entry.kind !== 'deal' && (
              <Button variant="quiet" isDisabled={busy} onPress={onKeep}>
                Keep
              </Button>
            )}
          </>
        )}
      </div>
    </li>
  )
}

function EntryLink({ entry }: { entry: RetentionEntry }) {
  const id = entry.record_id
  switch (entry.kind) {
    case 'organization':
      return (
        <Link to="/organizations/$organizationId" params={{ organizationId: id }} className="cell-title">
          {entry.name}
        </Link>
      )
    case 'contact':
      return (
        <Link to="/contacts/$contactId" params={{ contactId: id }} className="cell-title">
          {entry.name}
        </Link>
      )
    case 'deal':
      return (
        <Link to="/deals/$dealId" params={{ dealId: id }} className="cell-title">
          {entry.name}
        </Link>
      )
  }
}
