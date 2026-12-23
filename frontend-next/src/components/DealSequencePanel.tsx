import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from '@tanstack/react-router'
import { useState } from 'react'
import type { Api } from '../api/client'
import type { DealRead, SequenceEnrollmentRead } from '../api/types'
import { formatDateTime } from '../format'
import {
  channelLabel,
  dealEnrollmentsQuery,
  endedLabel,
  fillPlaceholders,
  invalidateSequences,
  skipStep,
  startSequence,
  statusLabel,
  stepLabel,
  stepStateLabel,
  stopSequence,
  templatesQuery,
} from '../sequences'
import { Button } from './ui/Button'
import { ConfirmDialog } from './ui/ConfirmDialog'
import { Select } from './ui/Select'

// The deal page's "Sequence" panel (#548): where the deal stands in its
// outreach sequence, or a way to start one.
export function DealSequencePanel({ api, deal, now }: { api: Api; deal: DealRead; now: number }) {
  const { data, error, isPending } = useQuery(dealEnrollmentsQuery(api, deal.id))
  if (isPending) return null
  if (error)
    return (
      <section className="panel" aria-label="Sequence">
        <div className="panel-body">
          <p className="form-error">{error.message}</p>
        </div>
      </section>
    )
  const active = data.items.find((e) => e.status === 'active')
  const last = data.items.find((e) => e.status !== 'active')
  const canStart = !active && !deal.archived_at && (deal.stage === 'draft' || deal.stage === 'lead')
  // Nothing to say about a deal that never had a sequence and cannot start one.
  if (!active && !last && !canStart) return null

  return (
    <section className="panel" aria-label="Sequence">
      <div className="panel-header">
        <h2>Sequence</h2>
      </div>
      <div className="panel-body">
        {active ? (
          <ActiveSequence api={api} enrollment={active} now={now} />
        ) : (
          <>
            {last && (
              <p className="muted sequence-last">
                Last sequence: {last.template_name}, <strong>{endedLabel(last).toLowerCase()}</strong>
                {last.ended_at ? ` on ${formatDateTime(last.ended_at)}` : ''}.
              </p>
            )}
            {canStart && <StartSequence api={api} dealId={deal.id} />}
          </>
        )}
      </div>
    </section>
  )
}

function ActiveSequence({ api, enrollment, now }: { api: Api; enrollment: SequenceEnrollmentRead; now: number }) {
  const queryClient = useQueryClient()
  const [confirming, setConfirming] = useState<'skip' | 'stop' | null>(null)
  const act = useMutation({
    mutationFn: (what: 'skip' | 'stop') =>
      what === 'skip' ? skipStep(api, enrollment.id) : stopSequence(api, enrollment.id),
    onSuccess: async () => {
      await invalidateSequences(queryClient)
      setConfirming(null)
    },
  })
  const late = enrollment.next_due !== null && Date.parse(enrollment.next_due) < now

  return (
    <>
      <p>
        <strong>{enrollment.template_name}</strong> <span className="badge" data-tone="accent">{statusLabel('active')}</span>
      </p>
      <p>
        {stepLabel(enrollment)}
        {enrollment.next_due && (
          <>
            {' · next due '}
            <span className={late ? 'late' : undefined}>{formatDateTime(enrollment.next_due)}</span>
          </>
        )}
        {enrollment.current_task_id && !enrollment.current_task_archived && (
          <>
            {' · '}
            <Link to="/tasks/$taskId" params={{ taskId: enrollment.current_task_id }}>
              Open the task
            </Link>
          </>
        )}
      </p>
      {enrollment.current_task_archived && (
        <p className="notice" role="status">
          The task for this step was archived by hand. Skip the step or stop the sequence to carry on.
        </p>
      )}
      <ol className="sequence-progress" aria-label="Steps">
        {enrollment.steps.map((s) => (
          <li key={s.id} data-state={s.status}>
            <span>
              {s.position}. {fillPlaceholders(s.title, enrollment)}
            </span>
            <span className="muted small sequence-state">
              {channelLabel(s.channel)} · {stepStateLabel(s)}
            </span>
          </li>
        ))}
      </ol>
      <div className="form-actions sequence-actions">
        <Button variant="quiet" onPress={() => setConfirming('skip')}>
          Skip step
        </Button>
        <Button variant="quiet" onPress={() => setConfirming('stop')}>
          Stop sequence
        </Button>
      </div>
      <ConfirmDialog
        title={confirming === 'skip' ? 'Skip this step' : 'Stop the sequence'}
        isOpen={confirming !== null}
        onOpenChange={(open) => {
          if (!open) {
            act.reset()
            setConfirming(null)
          }
        }}
        onConfirm={() => confirming && act.mutate(confirming)}
        confirmLabel={confirming === 'skip' ? 'Skip step' : 'Stop sequence'}
        pendingLabel="Working…"
        pending={act.isPending}
        error={act.error}
      >
        {confirming === 'skip' ? (
          <p>The task of this step is archived, not completed, and the next step is opened.</p>
        ) : (
          <p>The open task is archived and no further steps are created. The deal stays as it is.</p>
        )}
      </ConfirmDialog>
    </>
  )
}

function StartSequence({ api, dealId }: { api: Api; dealId: string }) {
  const queryClient = useQueryClient()
  const templates = useQuery(templatesQuery(api))
  const [chosen, setChosen] = useState('')
  const start = useMutation({
    mutationFn: (templateId: string) => startSequence(api, { sequence_template_id: templateId, deal_id: dealId }),
    onSuccess: () => invalidateSequences(queryClient),
  })
  if (templates.isPending) return <p className="muted">Loading…</p>
  if (templates.error) return <p className="form-error">{templates.error.message}</p>
  if (templates.data.items.length === 0)
    return (
      <p className="muted">
        No sequence to start. <Link to="/account/sequences">Create one</Link>.
      </p>
    )
  const selected = chosen || templates.data.items[0].id

  return (
    <>
      <Select
        label="Start sequence"
        options={templates.data.items.map((t) => ({ value: t.id, label: t.name }))}
        value={selected}
        onChange={(v) => v && setChosen(v)}
      />
      {start.error && (
        <p className="form-error" role="alert">
          {start.error.message}
        </p>
      )}
      <div className="form-actions sequence-start">
        <Button onPress={() => start.mutate(selected)} isDisabled={start.isPending}>
          {start.isPending ? 'Starting…' : 'Start sequence'}
        </Button>
      </div>
    </>
  )
}
