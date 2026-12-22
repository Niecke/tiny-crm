import { useQuery } from '@tanstack/react-query'
import { createFileRoute, Link } from '@tanstack/react-router'
import { useEffect, useState } from 'react'
import { Cell, Column, Row, Table, TableBody, TableHeader } from 'react-aria-components'
import { Pagination } from '../../../components/ui/Pagination'
import { SearchField } from '../../../components/ui/SearchField'
import { Select } from '../../../components/ui/Select'
import { PAGE_SIZE } from '../../../contacts'
import { stageLabel } from '../../../deals'
import { formatDay } from '../../../format'
import {
  displayDomain,
  leadsQuery,
  scoreOptions,
  statusLabel,
  statusOptions,
  statusTone,
  verdictLabel,
  verdictOptions,
  verdictTone,
} from '../../../leads'
import { useDebounced } from '../../../useDebounced'

export const Route = createFileRoute('/_authed/leads/')({
  component: Leads,
})

// A debounced text filter that writes itself into the URL. The URL update
// merges into the previous search, so the three text fields do not overwrite
// one another.
function useTextFilter(value: string, key: 'q' | 'city' | 'industry') {
  const navigate = Route.useNavigate()
  const [input, setInput] = useState(value)
  const debounced = useDebounced(input.trim())
  useEffect(() => {
    if (debounced !== value)
      void navigate({
        search: (prev) => ({
          ...prev,
          [key]: debounced || undefined,
          page: undefined,
        }),
        replace: true,
      })
  }, [debounced, value, key, navigate])
  return [input, setInput, debounced] as const
}

// Research candidates, best score first. Open one to read its report and
// promote it.
function Leads() {
  const { api } = Route.useRouteContext()
  const filters = Route.useSearch()
  const { q = '', score, verdict, city = '', industry = '', status, page = 1 } = filters
  const navigate = Route.useNavigate()
  const [qInput, setQInput, qSearch] = useTextFilter(q, 'q')
  const [cityInput, setCityInput, citySearch] = useTextFilter(city, 'city')
  const [industryInput, setIndustryInput, industrySearch] = useTextFilter(industry, 'industry')

  const { data, error, isPending, isPlaceholderData } = useQuery(
    leadsQuery(api, {
      q: qSearch,
      score,
      verdict,
      city: citySearch,
      industry: industrySearch,
      status,
      page,
    }),
  )
  const set = (patch: Record<string, unknown>) =>
    void navigate({
      search: (prev) => ({ ...prev, ...patch, page: undefined }),
      replace: true,
    })

  return (
    <div className="page">
      <header className="page-header">
        <h1>Leads</h1>
        <p>
          Companies found by research, best score first.
          {data && ` ${data.total} in total.`}
        </p>
      </header>

      <div className="toolbar filters">
        <SearchField label="Search leads" placeholder="Search companies" value={qInput} onChange={setQInput} />
        <Select
          label="Minimum score"
          hideLabel
          emptyLabel="Any score"
          options={scoreOptions}
          value={score === undefined ? '' : String(score)}
          onChange={(v) => set({ score: v ? Number(v) : undefined })}
        />
        <Select
          label="Verdict"
          hideLabel
          emptyLabel="All verdicts"
          options={verdictOptions}
          value={verdict ?? ''}
          onChange={(v) => set({ verdict: v || undefined })}
        />
        <Select
          label="Status"
          hideLabel
          emptyLabel="All statuses"
          options={statusOptions}
          value={status ?? ''}
          onChange={(v) => set({ status: v || undefined })}
        />
        <SearchField label="Filter by city" placeholder="City" value={cityInput} onChange={setCityInput} />
        <SearchField
          label="Filter by industry"
          placeholder="Industry"
          value={industryInput}
          onChange={setIndustryInput}
        />
      </div>

      {isPending ? (
        <p className="muted">Loading…</p>
      ) : error ? (
        <p className="form-error">{error.message}</p>
      ) : data.items.length === 0 && page === 1 ? (
        <p className="muted">No leads here.</p>
      ) : (
        <>
          <div className="panel table-wrap" data-stale={isPlaceholderData || undefined}>
            <Table
              aria-label="Leads"
              className="table leads-table"
              onRowAction={(id) =>
                navigate({
                  to: '/leads/$leadId',
                  params: { leadId: String(id) },
                  search: filters,
                })
              }
            >
              <TableHeader>
                <Column isRowHeader className="col-company">
                  Company
                </Column>
                <Column className="col-short">Score</Column>
                <Column className="col-short">Verdict</Column>
                <Column className="col-optional">City</Column>
                <Column className="col-optional">Industry</Column>
                <Column className="col-status">Status</Column>
                <Column className="col-optional col-deal">Deal</Column>
                <Column className="col-optional col-activity">Last activity</Column>
              </TableHeader>
              <TableBody items={data.items}>
                {(l) => (
                  <Row id={l.id} className="table-row">
                    <Cell className="col-company">
                      <span className="cell-main">
                        <span className="cell-title">
                          {l.company_name}
                          {l.promoted_organization_id && (
                            <>
                              {' '}
                              <span className="badge" data-tone="success">
                                Promoted
                              </span>
                            </>
                          )}
                        </span>
                        {l.domain && <span className="cell-meta">{displayDomain(l.domain)}</span>}
                      </span>
                    </Cell>
                    <Cell>{l.score ?? <span className="muted">—</span>}</Cell>
                    <Cell>
                      {l.verdict ? (
                        <span className="badge" data-tone={verdictTone(l.verdict)}>
                          {verdictLabel(l.verdict)}
                        </span>
                      ) : (
                        <span className="muted">—</span>
                      )}
                    </Cell>
                    <Cell className="col-optional muted">{l.city ?? '—'}</Cell>
                    <Cell className="col-optional muted">{l.industry ?? '—'}</Cell>
                    <Cell>
                      <span className="badge" data-tone={statusTone(l.status)}>
                        {statusLabel(l.status)}
                      </span>
                    </Cell>
                    <Cell className="col-optional">
                      {l.open_deal ? (
                        <span className="cell-main">
                          {/* The deal opens the deal; the row opens the lead. */}
                          <Link to="/deals/$dealId" params={{ dealId: l.open_deal.id }} className="cell-title">
                            {l.open_deal.title}
                          </Link>
                          <span className="cell-meta">{stageLabel(l.open_deal.stage)}</span>
                        </span>
                      ) : (
                        <span className="muted">—</span>
                      )}
                    </Cell>
                    <Cell className="col-optional muted">{l.last_activity_on ? formatDay(l.last_activity_on) : '—'}</Cell>
                  </Row>
                )}
              </TableBody>
            </Table>
          </div>
          <Pagination
            page={page}
            pageSize={PAGE_SIZE}
            total={data.total}
            isStale={isPlaceholderData}
            onChange={(next) =>
              void navigate({
                search: (prev) => ({
                  ...prev,
                  page: next > 1 ? next : undefined,
                }),
              })
            }
          />
        </>
      )}
    </div>
  )
}
