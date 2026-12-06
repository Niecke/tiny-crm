import { useQuery } from '@tanstack/react-query'
import { createFileRoute, Link } from '@tanstack/react-router'
import { useEffect, useState } from 'react'
import { Cell, Column, Row, Table, TableBody, TableHeader } from 'react-aria-components'
import { ArchivedToggle } from '../../../components/Archive'
import { Pagination } from '../../../components/ui/Pagination'
import { SearchField } from '../../../components/ui/SearchField'
import { Select } from '../../../components/ui/Select'
import { PAGE_SIZE } from '../../../contacts'
import { formatDay } from '../../../format'
import {
  isOverdue,
  profilesQuery,
  rateLabel,
  statusLabel,
  statusOptions,
  todayIso,
  typeLabel,
  typeOptions,
} from '../../../profiles'
import { useDebounced } from '../../../useDebounced'
import { safeUrl } from '../../../watches'

export const Route = createFileRoute('/_authed/profiles/')({
  component: Profiles,
})

// Every profile and listing side by side, so differing rates and
// availabilities show at a glance. Oldest review first.
function Profiles() {
  const { api } = Route.useRouteContext()
  const filters = Route.useSearch()
  const { q = '', type, status, sort, archived = false, page = 1 } = filters
  const navigate = Route.useNavigate()
  const [input, setInput] = useState(q)
  const search = useDebounced(input.trim())
  useEffect(() => {
    if (search !== q)
      void navigate({ search: (prev) => ({ ...prev, q: search || undefined, page: undefined }), replace: true })
  }, [search, q, navigate])

  const { data, error, isPending, isPlaceholderData } = useQuery(
    profilesQuery(api, { q: search, type, status, sort: sort ?? 'last_reviewed', archived, page }),
  )
  const [today] = useState(() => todayIso())
  const descending = sort === '-last_reviewed'

  return (
    <div className="page">
      <header className="page-header page-header-row">
        <div className="page-header">
          <h1>Profiles &amp; listings</h1>
          <p>Platform profiles and agency listings, with their rate, availability and last review.</p>
        </div>
        <Link to="/profiles/new" search={filters} className="button">
          New profile
        </Link>
      </header>

      <div className="toolbar filters">
        <SearchField label="Search profiles" placeholder="Search names" value={input} onChange={setInput} />
        <Select
          label="Type"
          hideLabel
          emptyLabel="All types"
          options={typeOptions.map((o) => ({ value: o.value, label: o.plural }))}
          value={type ?? ''}
          onChange={(v) =>
            void navigate({ search: (prev) => ({ ...prev, type: v || undefined, page: undefined }), replace: true })
          }
        />
        <Select
          label="Status"
          hideLabel
          emptyLabel="All statuses"
          options={statusOptions}
          value={status ?? ''}
          onChange={(v) =>
            void navigate({ search: (prev) => ({ ...prev, status: v || undefined, page: undefined }), replace: true })
          }
        />
        <ArchivedToggle
          isSelected={archived}
          onChange={(v) =>
            void navigate({ search: (prev) => ({ ...prev, archived: v || undefined, page: undefined }), replace: true })
          }
        />
      </div>

      {isPending ? (
        <p className="muted">Loading…</p>
      ) : error ? (
        <p className="form-error">{error.message}</p>
      ) : data.items.length === 0 && page === 1 ? (
        <p className="muted">{archived ? 'Nothing archived.' : 'No profiles here.'}</p>
      ) : (
        <>
          <div className="panel table-wrap" data-stale={isPlaceholderData || undefined}>
            <Table
              aria-label="Profiles"
              className="table"
              sortDescriptor={{ column: 'last_reviewed', direction: descending ? 'descending' : 'ascending' }}
              onSortChange={() =>
                void navigate({
                  search: (prev) => ({ ...prev, sort: descending ? undefined : '-last_reviewed', page: undefined }),
                  replace: true,
                })
              }
              onRowAction={(id) =>
                navigate({ to: '/profiles/$profileId', params: { profileId: String(id) }, search: filters })
              }
            >
              <TableHeader>
                <Column isRowHeader>Profile</Column>
                <Column>Status</Column>
                <Column className="col-optional">Day rate</Column>
                <Column className="col-optional">Availability</Column>
                <Column id="last_reviewed" allowsSorting>
                  {({ sortDirection }) => (
                    <span className="sortable">
                      Last reviewed <span aria-hidden="true">{sortDirection === 'descending' ? '↓' : '↑'}</span>
                    </span>
                  )}
                </Column>
              </TableHeader>
              <TableBody items={data.items}>
                {(p) => {
                  const overdue = isOverdue(p, today)
                  return (
                    <Row id={p.id} className="table-row" data-overdue={overdue || undefined}>
                      <Cell>
                        <span className="cell-main">
                          <span className="cell-title">
                            {p.name}
                            {p.profile_url && (
                              <>
                                {' '}
                                <a
                                  href={safeUrl(p.profile_url)}
                                  target="_blank"
                                  rel="noreferrer"
                                  aria-label={`Open ${p.name} profile`}
                                  onClick={(e) => e.stopPropagation()}
                                >
                                  ↗
                                </a>
                              </>
                            )}
                          </span>
                          <span className="cell-meta">
                            {[typeLabel(p.type), p.organization_name].filter(Boolean).join(' · ')}
                          </span>
                        </span>
                      </Cell>
                      <Cell className="muted">{statusLabel(p.status)}</Cell>
                      <Cell className="col-optional">{rateLabel(p) ?? <span className="muted">—</span>}</Cell>
                      <Cell className="col-optional muted">{p.availability ?? '—'}</Cell>
                      <Cell>
                        <span className="cell-main">
                          <span>{p.last_reviewed_on ? formatDay(p.last_reviewed_on) : 'Never'}</span>
                          {overdue && (
                            <span className="badge" data-tone="warning">
                              overdue
                            </span>
                          )}
                        </span>
                      </Cell>
                    </Row>
                  )
                }}
              </TableBody>
            </Table>
          </div>
          <Pagination
            page={page}
            pageSize={PAGE_SIZE}
            total={data.total}
            isStale={isPlaceholderData}
            onChange={(next) => void navigate({ search: (prev) => ({ ...prev, page: next > 1 ? next : undefined }) })}
          />
        </>
      )}
    </div>
  )
}
