import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { createFileRoute, Link, useNavigate } from '@tanstack/react-router'
import { useState } from 'react'
import { Tab, TabList, TabPanel, Tabs } from 'react-aria-components'
import { z } from 'zod'
import { ApiError } from '../../../../api/client'
import type { DealRead } from '../../../../api/types'
import { ArchiveButton, ArchivedNotice } from '../../../../components/Archive'
import { useArchive } from '../../../../useArchive'
import { DocumentRows } from '../../../../components/DocumentRows'
import { DealSequencePanel } from '../../../../components/DealSequencePanel'
import { InteractionList } from '../../../../components/InteractionList'
import { LostReasonDialog } from '../../../../components/LostReasonDialog'
import { Fact, Facts, Notes, ProfileMain } from '../../../../components/RecordPage'
import { TaskList } from '../../../../components/TaskList'
import { Button } from '../../../../components/ui/Button'
import { Checkbox } from '../../../../components/ui/Checkbox'
import { Select } from '../../../../components/ui/Select'
import {
  archiveDeal,
  cpvTypeOptions,
  deadlineDistance,
  canStartProject,
  dealQuery,
  dealValue,
  deleteDeal,
  fitOptions,
  isDecided,
  lostCategoryOptions,
  optionLabel,
  probabilityFact,
  procedureOptions,
  restoreDeal,
  type Stage,
  stageLabel,
  stageOptions,
  stageTone,
  triStateLabel,
} from '../../../../deals'
import { labelOf, sourceOptions } from '../../../../contacts'
import { linkedDocumentsQuery } from '../../../../documents'
import { formatDate, formatDateTime, formatDay, localDay } from '../../../../format'
import { linkedInteractionsQuery, useToggleHappened } from '../../../../interactions'
import { createLetter, dealLettersQuery, invalidateLetters, isSent, letterTitle } from '../../../../letters'
import { dealProjectsQuery } from '../../../../projects'
import { sequenceNotice } from '../../../../sequences'
import { linkedTasksQuery, useToggleDone } from '../../../../tasks'
import { useMoveDeal } from '../../../../useMoveDeal'
import { useSelectedTabInView } from '../../../../useSelectedTabInView'

const tabs = ['tasks', 'interactions', 'documents', 'letters', 'projects'] as const
type TabId = (typeof tabs)[number]

const searchSchema = z.object({
  tab: z.enum(tabs).optional().catch(undefined),
})

export const Route = createFileRoute('/_authed/deals/$dealId/')({
  validateSearch: searchSchema,
  component: DealDetail,
})

function DealDetail() {
  const { api } = Route.useRouteContext()
  const { dealId } = Route.useParams()
  const { tab = 'tasks', ...filters } = Route.useSearch()
  const navigate = useNavigate()
  const deal = useQuery(dealQuery(api, dealId))
  const [showDone, setShowDone] = useState(false)
  const tasks = useQuery(linkedTasksQuery(api, { deal_id: dealId }, showDone))
  const interactions = useQuery(linkedInteractionsQuery(api, { deal_id: dealId }))
  const documents = useQuery(linkedDocumentsQuery(api, { deal_id: dealId }))
  const projects = useQuery(dealProjectsQuery(api, dealId))
  const letters = useQuery(dealLettersQuery(api, dealId))
  const queryClient = useQueryClient()
  const newLetter = useMutation({
    mutationFn: () => createLetter(api, dealId),
    onSuccess: async (created) => {
      await invalidateLetters(queryClient)
      await navigate({ to: '/deals/$dealId/letters/$letterId', params: { dealId, letterId: created.id } })
    },
  })
  const taskToggle = useToggleDone(api)
  const happened = useToggleHappened(api)
  const mover = useMoveDeal(api)
  const [now] = useState(() => Date.now())
  const tabsRef = useSelectedTabInView(tab, deal.isSuccess)

  const archiving = useArchive({
    queryKey: dealQuery(api, dealId).queryKey,
    archive: () => archiveDeal(api, dealId),
    restore: () => restoreDeal(api, dealId),
    remove: () => deleteDeal(api, dealId),
    leave: () => navigate({ to: '/deals', search: filters, replace: true }),
  })

  const back = (
    <Link to="/deals" search={filters} className="back-link">
      ← Deals
    </Link>
  )

  if (deal.isPending || deal.error) {
    return (
      <div className="page">
        {back}
        {deal.isPending ? (
          <p className="muted">Loading…</p>
        ) : (
          <p className="form-error">
            {deal.error instanceof ApiError && deal.error.status === 404
              ? 'This deal does not exist, or was deleted.'
              : deal.error.message}
          </p>
        )}
      </div>
    )
  }

  const d = deal.data
  const counts: Record<TabId, number | undefined> = {
    tasks: tasks.data?.total,
    interactions: interactions.data?.total,
    documents: documents.data?.total,
    letters: letters.data?.total,
    projects: projects.data?.total,
  }

  return (
    <div className="page page-record">
      {back}

      <ArchivedNotice record={d} noun="deal" name={d.title} archiving={archiving}>
        Its stage history and its letters go with it; its tasks, interactions and documents are kept.
      </ArchivedNotice>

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
            <ArchiveButton archiving={archiving} />
            {/* Won or running: open the project it pays for, already linked. */}
            {canStartProject(d) && (
              <Link to="/projects/new" search={{ deal_id: dealId, name: d.title }} className="button button-quiet">
                Start project
              </Link>
            )}
            {!d.anonymized_at && (
              <Link to="/deals/$dealId/edit" params={{ dealId }} search={filters} className="button button-quiet">
                Edit
              </Link>
            )}
          </div>
        )}
      </header>

      {d.anonymized_at && (
        <p className="notice">Personal data was removed on {formatDate(d.anonymized_at)}.</p>
      )}

      {mover.error && (
        <p className="form-error" role="alert">
          Could not move the deal: {mover.error.message}
        </p>
      )}

      <div className="profile">
        <ProfileMain>
          <DealFacts deal={d} onMove={(stage) => mover.move(d, stage)} moving={mover.pendingId === d.id} />
          {!d.anonymized_at && <DealSequencePanel api={api} deal={d} now={now} />}
          {d.deal_kind === 'tender' && <TenderFacts deal={d} now={now} />}
          {d.notes && <Notes>{d.notes}</Notes>}
        </ProfileMain>

        <Tabs
          className="panel"
          selectedKey={tab}
          onSelectionChange={(key) => {
            const next = tabs.find((t) => t === key) ?? 'tasks'
            void navigate({
              to: '.',
              search: { ...filters, tab: next === 'tasks' ? undefined : next },
              replace: true,
            })
          }}
        >
          <TabList className="tabs" aria-label="Linked records" ref={tabsRef}>
            {tabs.map((t) => (
              <Tab key={t} id={t} className="tab">
                {t[0].toUpperCase() + t.slice(1)}
                {counts[t] !== undefined && <span className="tab-count">{counts[t]}</span>}
              </Tab>
            ))}
          </TabList>

          <TabPanel id="tasks" className="panel-body">
            <div className="tab-toolbar">
              <Checkbox isSelected={showDone} onChange={setShowDone}>
                Show done
              </Checkbox>
              <Link to="/tasks/new" search={{ dealId, dealTitle: d.title }} className="button button-quiet">
                Add task
              </Link>
            </div>
            {taskToggle.repeated && (
              <p className="notice" role="status">
                Repeated: “{taskToggle.repeated.title}” is due again {formatDay(localDay(taskToggle.repeated.due))}.
              </p>
            )}
            {taskToggle.sequence && (
              <p className="notice" role="status">
                {sequenceNotice(taskToggle.sequence)}
              </p>
            )}
            {tasks.isPending ? (
              <p className="muted">Loading…</p>
            ) : tasks.error ? (
              <p className="form-error">{tasks.error.message}</p>
            ) : tasks.data.items.length === 0 ? (
              <p className="muted">{showDone ? 'No tasks about this deal.' : 'Nothing outstanding.'}</p>
            ) : (
              <TaskList
                tasks={tasks.data.items}
                onToggle={taskToggle.toggle}
                pendingId={taskToggle.pendingId}
                hideAbout="deal"
                now={now}
              />
            )}
          </TabPanel>

          <TabPanel id="interactions" className="panel-body">
            <div className="tab-toolbar">
              <Link to="/interactions/new" search={{ dealId }} className="button button-quiet">
                Log interaction
              </Link>
            </div>
            {interactions.isPending ? (
              <p className="muted">Loading…</p>
            ) : interactions.error ? (
              <p className="form-error">{interactions.error.message}</p>
            ) : interactions.data.items.length === 0 ? (
              <p className="muted">Nothing logged here yet.</p>
            ) : (
              <InteractionList
                items={interactions.data.items}
                onToggle={happened.toggle}
                pendingId={happened.pendingId}
                now={now}
                compact
              />
            )}
          </TabPanel>

          <TabPanel id="documents" className="panel-body">
            <div className="tab-toolbar">
              <Link to="/documents/new" search={{ dealId }} className="button button-quiet">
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
          </TabPanel>

          <TabPanel id="letters" className="panel-body">
            {/* A letter needs a deal that is still being worked on; the API
                refuses the rest, so the button is not offered. */}
            {!d.archived_at && d.is_open && (
              <div className="tab-toolbar">
                <Button variant="quiet" onPress={() => newLetter.mutate()} isDisabled={newLetter.isPending}>
                  {newLetter.isPending ? 'Creating…' : 'New letter'}
                </Button>
              </div>
            )}
            {newLetter.error && (
              <p className="form-error" role="alert">
                {newLetter.error.message}
              </p>
            )}
            {letters.isPending ? (
              <p className="muted">Loading…</p>
            ) : letters.error ? (
              <p className="form-error">{letters.error.message}</p>
            ) : letters.data.items.length === 0 ? (
              <p className="muted">No letters on this deal yet.</p>
            ) : (
              <ul className="rows">
                {letters.data.items.map((l) => (
                  <li key={l.id}>
                    <span className="row-main">
                      <Link
                        to="/deals/$dealId/letters/$letterId"
                        params={{ dealId, letterId: l.id }}
                        className="row-link cell-title"
                      >
                        {letterTitle(l)}
                      </Link>
                      <span className="row-meta">
                        {l.sent_on
                          ? `Sent ${formatDay(l.sent_on)}`
                          : `Created ${formatDay(localDay(l.created_at))}`}
                        {l.recipient_company && ` · ${l.recipient_company}`}
                      </span>
                    </span>
                    <span className="badge" data-tone={isSent(l) ? 'success' : undefined}>
                      {isSent(l) ? 'Sent' : 'Draft'}
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </TabPanel>

          <TabPanel id="projects" className="panel-body">
            {projects.isPending ? (
              <p className="muted">Loading…</p>
            ) : projects.error ? (
              <p className="form-error">{projects.error.message}</p>
            ) : projects.data.items.length === 0 ? (
              <p className="muted">No project for this deal yet.</p>
            ) : (
              <ul className="rows">
                {projects.data.items.map((p) => (
                  <li key={p.id}>
                    <span className="row-main">
                      <Link to="/projects/$projectId" params={{ projectId: p.id }} className="row-link cell-title">
                        {p.name}
                      </Link>
                      <span className="row-meta">
                        {p.end_date
                          ? `${formatDay(p.start_date)} – ${formatDay(p.end_date)}`
                          : `From ${formatDay(p.start_date)}`}
                      </span>
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </TabPanel>
        </Tabs>
      </div>

      <LostReasonDialog deal={mover.askingWhy} onConfirm={mover.confirmLost} onCancel={mover.cancelLost} />
    </div>
  )
}

function DealFacts({ deal: d, onMove, moving }: { deal: DealRead; onMove: (stage: Stage) => void; moving: boolean }) {
  const { headline, detail } = dealValue(d)
  const decided = isDecided(d.stage)
  const probability = probabilityFact(d)
  return (
    <Facts
      before={
        <div className="deal-head">
          <div className="deal-value">
            <span className="deal-headline">{headline ?? <span className="muted">No value yet</span>}</span>
            {detail && <span className="row-meta">{detail}</span>}
          </div>
          {/* The one move the pipeline is made of; Lost asks why first. An
              archived deal cannot be moved, and its stage is in the header. */}
          {!d.archived_at && !d.anonymized_at && (
            <Select
              label={moving ? 'Stage (moving…)' : 'Stage'}
              options={stageOptions}
              value={d.stage}
              onChange={(v) => v && onMove(v)}
            />
          )}
        </div>
      }
    >
      {d.contact_id && (
        <Fact label="Contact">
          <Link to="/contacts/$contactId" params={{ contactId: d.contact_id }}>
            {d.contact_name}
          </Link>
        </Fact>
      )}
      {d.expected_close_date && (
        <Fact label={decided ? 'Was expected to close' : 'Expected close'}>{formatDay(d.expected_close_date)}</Fact>
      )}
      {d.closed_at && <Fact label="Decided">{formatDateTime(d.closed_at)}</Fact>}
      {probability && (
        <Fact label="Probability">
          {probability.value}
          {probability.stageDefault && <span className="muted"> (stage default)</span>}
        </Fact>
      )}
      {d.lost_category && <Fact label="Lost category">{labelOf(lostCategoryOptions, d.lost_category)}</Fact>}
      {d.lost_reason && <Fact label="Lost because">{d.lost_reason}</Fact>}
      {d.revisit_at && <Fact label="Revisit on">{formatDay(d.revisit_at)}</Fact>}
      {d.source && <Fact label="Source">{labelOf(sourceOptions, d.source)}</Fact>}
    </Facts>
  )
}

// The tender half of a deal (#129): the deadline first, because it is the one
// fact that cannot be fixed later; then the facts the bid/no-bid rests on.
function TenderFacts({ deal: d, now }: { deal: DealRead; now: number }) {
  return (
    <Facts label="Public tender" before={<h2 className="record-notes-title">Public tender</h2>}>
      <Fact label="Submission deadline">
        {d.submission_deadline ? (
          <>
            {formatDateTime(d.submission_deadline)}{' '}
            <span className="row-meta">({deadlineDistance(d.submission_deadline, new Date(now))})</span>
          </>
        ) : (
          <span className="muted">Not known yet</span>
        )}
      </Fact>
      {d.organization_name && <Fact label="Contracting authority">{d.organization_name}</Fact>}
      {d.procedure && <Fact label="Procedure">{optionLabel(procedureOptions, d.procedure)}</Fact>}
      {d.cpv_type && <Fact label="Type">{optionLabel(cpvTypeOptions, d.cpv_type)}</Fact>}
      <Fact label="SME suitable">{triStateLabel(d.sme_suitable)}</Fact>
      <Fact label="Consortium (ARGE) allowed">{triStateLabel(d.consortium_allowed)}</Fact>
      <Fact label="Several roles">{triStateLabel(d.multi_role)}</Fact>
      <Fact label="Fit">
        {d.fit ? (
          <>
            {optionLabel(fitOptions, d.fit)}
            {d.fit_reason && <span className="row-meta"> — {d.fit_reason}</span>}
          </>
        ) : (
          <span className="muted">Not decided</span>
        )}
      </Fact>
    </Facts>
  )
}
