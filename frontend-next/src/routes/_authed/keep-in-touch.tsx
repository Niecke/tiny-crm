import { useQuery } from '@tanstack/react-query'
import { createFileRoute, Link } from '@tanstack/react-router'
import { useState } from 'react'
import { z } from 'zod'
import type { KeepInTouchRead } from '../../api/types'
import { Button } from '../../components/ui/Button'
import { ConfirmDialog } from '../../components/ui/ConfirmDialog'
import { Pagination } from '../../components/ui/Pagination'
import { PAGE_SIZE } from '../../contacts'
import { directionArrow, kindLabel } from '../../interactions'
import { daysQuietText, isReactivation, keepInTouchQuery, reasonText, useSnooze, useStop } from '../../keepInTouch'
import { formatDate } from '../../format'

const searchSchema = z.object({
  page: z.number().int().min(1).optional().catch(undefined),
})

export const Route = createFileRoute('/_authed/keep-in-touch')({
  validateSearch: searchSchema,
  component: KeepInTouch,
})

// Who to write to (backend/app/keep_in_touch.py): contacts nobody has been in
// touch with for as long as their interval, and people worth waking up — a
// lost deal due for a second look, a finished project gone quiet. Logging a
// conversation takes a contact off the list; nothing here piles up as a task.
function KeepInTouch() {
  const { api } = Route.useRouteContext()
  const { page = 1 } = Route.useSearch()
  const navigate = Route.useNavigate()
  const { data, error, isPending, isPlaceholderData } = useQuery(keepInTouchQuery(api, page))
  const { snooze, pendingId, error: snoozeError } = useSnooze(api)
  const stop = useStop(api)
  const [stopping, setStopping] = useState<KeepInTouchRead | null>(null)

  return (
    <div className="page page-keep-in-touch">
      <header className="page-header">
        <h1>Keep in touch</h1>
        <p>People who have not heard from you for a while, longest first, and people worth reactivating.</p>
      </header>

      {snoozeError && <p className="form-error">{snoozeError.message}</p>}

      {isPending ? (
        <p className="muted">Loading…</p>
      ) : error ? (
        <p className="form-error">{error.message}</p>
      ) : data.items.length === 0 && page === 1 ? (
        <p className="today-clear">Nobody is due.</p>
      ) : (
        <>
          <ul className="keep-in-touch-list" data-stale={isPlaceholderData || undefined}>
            {data.items.map((row) => (
              <KeepInTouchRow
                key={row.contact.id}
                row={row}
                snoozing={pendingId === row.contact.id}
                onSnooze={() => snooze(row.contact.id)}
                onStop={() => setStopping(row)}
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
        title="Stop keeping in touch?"
        isOpen={stopping !== null}
        onOpenChange={(open) => {
          if (!open) setStopping(null)
        }}
        onConfirm={() => {
          if (stopping) stop.mutate(stopping.contact.id, { onSuccess: () => setStopping(null) })
        }}
        confirmLabel="Stop"
        pendingLabel="Stopping…"
        pending={stop.isPending}
        error={stop.error}
      >
        <p>
          {stopping?.contact.name} is taken off the list and the interval is switched off. A lost deal or finished
          project that comes later brings them back.
        </p>
      </ConfirmDialog>
    </div>
  )
}

function KeepInTouchRow({
  row,
  snoozing,
  onSnooze,
  onStop,
}: {
  row: KeepInTouchRead
  snoozing: boolean
  onSnooze: () => void
  onStop: () => void
}) {
  const { contact, last_interaction: last, lost_deal: lost, project } = row
  // "Logged contact" opens the form with the contact (and the lost deal) filled
  // in; saving goes back here, and the entry takes the contact off the list.
  const search = { contactId: contact.id, dealId: lost?.id }
  return (
    <li className="keep-in-touch-row panel">
      <div className="keep-in-touch-main">
        <Link to="/contacts/$contactId" params={{ contactId: contact.id }} className="cell-title">
          {contact.name}
        </Link>
        {contact.organization_name && <span className="muted"> · {contact.organization_name}</span>}
        {isReactivation(row) && (
          <span className="badge" data-tone="accent">
            Reactivate
          </span>
        )}
        <p className="muted small">
          {row.last_contact_at ? `${daysQuietText(row.days_quiet)} since the last contact` : `Never contacted, filed ${daysQuietText(row.days_quiet)} ago`}
          {last && (
            <>
              {' · '}
              {directionArrow(last.direction)} {kindLabel(last.kind)} on {formatDate(last.occurred_at)}: {last.subject}
            </>
          )}
        </p>
        <ul className="plain-list small">
          {row.reasons.map((reason) => (
            <li key={reason}>{reasonText(row, reason)}</li>
          ))}
        </ul>
        {(row.open_deals.length > 0 || lost || project) && (
          <p className="small">
            {row.open_deals.map((d) => (
              <Link key={d.id} to="/deals/$dealId" params={{ dealId: d.id }} className="chip-link">
                {d.title} · {d.stage}
              </Link>
            ))}
            {lost && (
              <Link to="/deals/$dealId" params={{ dealId: lost.id }} className="chip-link">
                Lost: {lost.title}
              </Link>
            )}
            {project && (
              <Link to="/projects/$projectId" params={{ projectId: project.id }} className="chip-link">
                Project: {project.name}
              </Link>
            )}
          </p>
        )}
      </div>
      <div className="keep-in-touch-actions">
        <Link to="/interactions/new" search={search} className="button">
          Logged contact
        </Link>
        <Button variant="quiet" isDisabled={snoozing} onPress={onSnooze}>
          {snoozing ? 'Snoozing…' : 'Snooze 30 days'}
        </Button>
        <Button variant="quiet" onPress={onStop}>
          Stop
        </Button>
      </div>
    </li>
  )
}
