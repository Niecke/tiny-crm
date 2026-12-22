import { useQuery } from '@tanstack/react-query'
import { createFileRoute, Link } from '@tanstack/react-router'
import { useState } from 'react'
import { ApiError } from '../../../api/client'
import { linkedDealsQuery, stageLabel } from '../../../deals'
import { formatDateTime, formatDay } from '../../../format'
import { Markdown } from '../../../components/Markdown'
import { LinkLeadDialog } from '../../../components/LinkLeadDialog'
import { PromoteLeadDialog } from '../../../components/PromoteLeadDialog'
import { Fact, Facts, Notes, ProfileMain, Rows } from '../../../components/RecordPage'
import { Button } from '../../../components/ui/Button'
import { categoryLabel, displayDomain, leadQuery, statusLabel, statusTone, verdictLabel, verdictTone } from '../../../leads'
import { safeUrl } from '../../../watches'

export const Route = createFileRoute('/_authed/leads/$leadId')({
  component: LeadDetail,
})

function LeadDetail() {
  const { api } = Route.useRouteContext()
  const { leadId } = Route.useParams()
  // The list's filters ride along, for the way back.
  const filters = Route.useSearch()
  const navigate = Route.useNavigate()
  const lead = useQuery(leadQuery(api, leadId))
  const orgId = lead.data?.promoted_organization_id ?? undefined
  const deals = useQuery({
    ...linkedDealsQuery(api, { organization_id: orgId }),
    enabled: orgId !== undefined,
  })
  const [promoting, setPromoting] = useState(false)
  const [linking, setLinking] = useState(false)

  if (lead.isPending || lead.error) {
    return (
      <div className="page">
        <Link to="/leads" search={filters} className="back-link">
          ← Leads
        </Link>
        {lead.isPending ? (
          <p className="muted">Loading…</p>
        ) : (
          <p className="form-error">
            {lead.error instanceof ApiError && lead.error.status === 404
              ? 'This lead does not exist.'
              : lead.error.message}
          </p>
        )}
      </div>
    )
  }

  const l = lead.data
  const place = [l.postal_code, l.city].filter(Boolean).join(' ')
  const address = [l.address, place].filter(Boolean).join(', ')
  const canPromote = !l.promoted_organization_id && l.status !== 'dnc'

  return (
    <div className="page page-record">
      <Link to="/leads" search={filters} className="back-link">
        ← Leads
      </Link>

      <header className="page-header page-header-row">
        <div className="page-header">
          <h1>{l.company_name}</h1>
          {(l.industry || l.domain) && <p>{[l.industry, l.domain && displayDomain(l.domain)].filter(Boolean).join(' · ')}</p>}
        </div>
        {canPromote && (
          <div className="header-actions">
            <Button variant="quiet" onPress={() => setLinking(true)}>
              Link to organization
            </Button>
            <Button onPress={() => setPromoting(true)}>Promote</Button>
          </div>
        )}
      </header>

      {l.status === 'dnc' && (
        <div className="notice" role="status">
          <p>
            Marked do not contact
            {l.dnc_at ? ` on ${formatDay(l.dnc_at.slice(0, 10))}` : ''}.{l.dnc_note ? ` ${l.dnc_note}` : ''}
          </p>
        </div>
      )}

      {l.promoted_organization_id && (
        <div className="notice" role="status">
          <p className="notice-line">
            <span className="badge" data-tone="success">
              Promoted
            </span>
            <span>to</span>
            <Link to="/organizations/$organizationId" params={{ organizationId: l.promoted_organization_id }}>
              {l.organization_name ?? 'the organization'}
            </Link>
          </p>
          <p className="small muted">Deals at {l.organization_name ?? 'this organization'}:</p>
          <Rows query={deals} empty="No deals yet.">
            {(d) => (
              <li key={d.id}>
                <span className="row-main">
                  <Link to="/deals/$dealId" params={{ dealId: d.id }} className="row-link">
                    {d.title}
                  </Link>
                </span>
                <span className="row-side muted">{stageLabel(d.stage)}</span>
              </li>
            )}
          </Rows>
        </div>
      )}

      <div className="profile">
        <ProfileMain>
          <Facts
            before={
              <div className="chips lead-chips">
                {l.verdict && (
                  <span className="badge" data-tone={verdictTone(l.verdict)}>
                    {verdictLabel(l.verdict)}
                  </span>
                )}
                <span className="badge" data-tone={statusTone(l.status)}>
                  {statusLabel(l.status)}
                </span>
              </div>
            }
          >
            {l.score !== null && <Fact label="Score">{l.score} / 10</Fact>}
            {l.category && <Fact label="Category">{categoryLabel(l.category)}</Fact>}
            {address && <Fact label="Address">{address}</Fact>}
            {l.firmenbuch_number && <Fact label="Firmenbuch number">{l.firmenbuch_number}</Fact>}
            {l.domain && (
              <Fact label="Domain">
                <a href={safeUrl(l.domain)} target="_blank" rel="noreferrer">
                  {l.domain}
                </a>
              </Fact>
            )}
            <Fact label="Source">
              {l.source_url ? (
                <a href={safeUrl(l.source_url)} target="_blank" rel="noreferrer">
                  {l.source}
                </a>
              ) : (
                l.source
              )}
            </Fact>
            <Fact label="Collected">{formatDay(l.collected_on)}</Fact>
            {l.contacted_at && <Fact label="Contacted">{formatDateTime(l.contacted_at)}</Fact>}
            {l.open_deal && (
              <Fact label="Deal">
                <Link to="/deals/$dealId" params={{ dealId: l.open_deal.id }}>
                  {l.open_deal.title}
                </Link>{' '}
                <span className="muted">· {stageLabel(l.open_deal.stage)}</span>
              </Fact>
            )}
            {l.last_activity_on && <Fact label="Last activity">{formatDay(l.last_activity_on)}</Fact>}
            {l.dnc_at && <Fact label="Do not contact since">{formatDateTime(l.dnc_at)}</Fact>}
            {l.dnc_note && <Fact label="Do not contact note">{l.dnc_note}</Fact>}
          </Facts>
        </ProfileMain>
        <div>
          {l.entry_angle ? (
            <Notes label="Report">
              <Markdown>{l.entry_angle}</Markdown>
            </Notes>
          ) : (
            <p className="muted">No report.</p>
          )}
        </div>
      </div>

      {canPromote && (
        <LinkLeadDialog
          lead={l}
          isOpen={linking}
          onOpenChange={setLinking}
          onLinked={() => setLinking(false)}
        />
      )}
      {canPromote && (
        <PromoteLeadDialog
          lead={l}
          isOpen={promoting}
          onOpenChange={setPromoting}
          onLinked={() => setPromoting(false)}
          onPromoted={(result) => {
            setPromoting(false)
            void navigate({
              to: '/deals/$dealId',
              params: { dealId: result.deal.id },
            })
          }}
        />
      )}
    </div>
  )
}
