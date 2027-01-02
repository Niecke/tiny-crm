import { useQuery } from '@tanstack/react-query'
import { createFileRoute, Link } from '@tanstack/react-router'
import { useEffect, useState } from 'react'
import { Cell, Column, Row, Table, TableBody, TableHeader } from 'react-aria-components'
import { ArchivedToggle } from '../../../components/Archive'
import { DealBoard } from '../../../components/DealBoard'
import { ImportDealsDialog } from '../../../components/ImportDealsDialog'
import { LostReasonDialog } from '../../../components/LostReasonDialog'
import { Pagination } from '../../../components/ui/Pagination'
import { SearchField } from '../../../components/ui/SearchField'
import { Segmented } from '../../../components/ui/Segmented'
import { Select } from '../../../components/ui/Select'
import { WonDialog } from '../../../components/WonDialog'
import { PAGE_SIZE } from '../../../contacts'
import {
  BOARD_LIMIT,
  boardQuery,
  dealsQuery,
  kindOptions,
  scopeOf,
  scopeOptions,
  stageLabel,
  stageTone,
  valueSummary,
} from '../../../deals'
import { formatDay } from '../../../format'
import { useDebounced } from '../../../useDebounced'
import { useMoveDeal } from '../../../useMoveDeal'

export const Route = createFileRoute('/_authed/deals/')({
  component: Deals,
})

// The pipeline: a board by default (#13), or a paged list.
function Deals() {
  const { api } = Route.useRouteContext()
  const filters = Route.useSearch()
  const { q = '', scope, kind, view, archived = false, page = 1 } = filters
  const navigate = Route.useNavigate()

  const [input, setInput] = useState(q)
  const search = useDebounced(input.trim())
  useEffect(() => {
    if (search !== q)
      void navigate({ search: (prev) => ({ ...prev, q: search || undefined, page: undefined }), replace: true })
  }, [search, q, navigate])

  const current = scopeOf(scope)
  // That list is ordered by the revisit date, so it shows that one.
  const revisiting = current.value === 'revisit'
  // The archive is always a list: the board is for moving deals, and an
  // archived deal cannot be moved.
  const asList = view === 'list' || archived
  const board = useQuery({ ...boardQuery(api, { q: search, scope, kind }), enabled: !asList })
  const list = useQuery({ ...dealsQuery(api, { q: search, scope, kind, archived, page }), enabled: asList })
  const mover = useMoveDeal(api)

  return (
    <div className="page page-wide">
      <header className="page-header page-header-row">
        <h1>Deals</h1>
        <div className="header-actions">
          <ImportDealsDialog api={api} />
          <Link to="/deals/new" search={filters} className="button">
            New deal
          </Link>
        </div>
      </header>

      <div className="toolbar filters">
        <SearchField label="Search deals" placeholder="Search titles" value={input} onChange={setInput} />
        <Select
          label="Show"
          hideLabel
          options={scopeOptions.map((o) => ({ value: o.value, label: o.label }))}
          value={current.value}
          onChange={(v) =>
            void navigate({
              search: (prev) => ({ ...prev, scope: v && v !== 'plate' ? v : undefined, page: undefined }),
              replace: true,
            })
          }
        />
        <Select
          label="Kind"
          hideLabel
          emptyLabel="All kinds"
          options={kindOptions}
          value={kind ?? ''}
          onChange={(v) =>
            void navigate({ search: (prev) => ({ ...prev, kind: v || undefined, page: undefined }), replace: true })
          }
        />
        <Segmented
          label="View"
          value={asList ? 'list' : 'board'}
          onChange={(v) =>
            void navigate({ search: (prev) => ({ ...prev, view: v === 'list' ? 'list' : undefined, page: undefined }), replace: true })
          }
          options={[
            { value: 'board', label: 'Board' },
            { value: 'list', label: 'List' },
          ]}
        />
        <ArchivedToggle
          isSelected={archived}
          onChange={(v) =>
            void navigate({ search: (prev) => ({ ...prev, archived: v || undefined, page: undefined }), replace: true })
          }
        />
      </div>

      {mover.error && (
        <p className="form-error" role="alert">
          Could not move the deal: {mover.error.message}
        </p>
      )}

      {!asList ? (
        board.isPending ? (
          <p className="muted">Loading…</p>
        ) : board.error ? (
          <p className="form-error">{board.error.message}</p>
        ) : (
          <>
            <DealBoard
              deals={board.data.items}
              columns={current.columns}
              onMove={mover.move}
              pendingId={mover.pendingId}
            />
            {board.data.total > BOARD_LIMIT && (
              <p className="muted small">
                Showing {BOARD_LIMIT} of {board.data.total}; the column counts and sums cover only the deals shown. Narrow the
                search or the scope to see the rest.
              </p>
            )}
          </>
        )
      ) : list.isPending ? (
        <p className="muted">Loading…</p>
      ) : list.error ? (
        <p className="form-error">{list.error.message}</p>
      ) : list.data.items.length === 0 && page === 1 ? (
        <p className="muted">
          {archived ? 'Nothing archived.' : current.value === 'plate' && !search ? 'Nothing on your plate.' : 'No deals here.'}
        </p>
      ) : (
        <>
          <div className="panel table-wrap" data-stale={list.isPlaceholderData || undefined}>
            <Table
              aria-label="Deals"
              className="table deals-table"
              onRowAction={(id) => navigate({ to: '/deals/$dealId', params: { dealId: String(id) }, search: filters })}
            >
              <TableHeader>
                <Column isRowHeader>Deal</Column>
                <Column className="col-optional">Value</Column>
                <Column className="col-optional">{revisiting ? 'Revisit' : 'Expected close'}</Column>
                <Column className="col-stage">Stage</Column>
              </TableHeader>
              <TableBody items={list.data.items}>
                {(d) => {
                  const date = revisiting ? d.revisit_at : d.expected_close_date
                  const value = valueSummary(d)
                  const stage = (
                    <span className="badge" data-tone={stageTone(d.stage)}>
                      {stageLabel(d.stage)}
                    </span>
                  )
                  return (
                    <Row id={d.id} className="table-row">
                      <Cell>
                        <span className="cell-main">
                          <span className="cell-title">{d.title}</span>
                          {(d.organization_name || d.contact_name) && (
                            <span className="cell-meta">{d.organization_name ?? d.contact_name}</span>
                          )}
                          {/* The hidden columns, shown under the title on a phone. */}
                          <span className="deal-list-facts">
                            {stage}
                            {value && <span>{value}</span>}
                            {date && (
                              <span className="muted">
                                {revisiting ? 'revisit' : 'by'} {formatDay(date)}
                              </span>
                            )}
                          </span>
                        </span>
                      </Cell>
                      <Cell className="col-optional">{value ?? <span className="muted">—</span>}</Cell>
                      <Cell className="col-optional muted">
                        {date ? formatDay(date) : '—'}
                      </Cell>
                      <Cell className="col-stage">{stage}</Cell>
                    </Row>
                  )
                }}
              </TableBody>
            </Table>
          </div>
          <Pagination
            page={page}
            pageSize={PAGE_SIZE}
            total={list.data.total}
            isStale={list.isPlaceholderData}
            onChange={(next) => void navigate({ search: (prev) => ({ ...prev, page: next > 1 ? next : undefined }) })}
          />
        </>
      )}

      <LostReasonDialog api={api} deal={mover.askingWhy} onConfirm={mover.confirmLost} onCancel={mover.cancelLost} />
      <WonDialog asking={mover.askingWon} onConfirm={mover.confirmWon} onCancel={mover.cancelWon} />
    </div>
  )
}
