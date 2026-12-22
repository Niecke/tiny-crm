import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import type { Api } from '../api/client'
import type { SequenceStep, SequenceTemplateRead } from '../api/types'
import {
  channelLabel,
  channelOptions,
  createTemplate,
  DEFAULT_REVISIT_DAYS,
  deleteTemplate,
  emptyStep,
  type EndAction,
  endActionOptions,
  MAX_STEPS,
  PLACEHOLDERS,
  templatesQuery,
  updateTemplate,
} from '../sequences'
import { Button } from './ui/Button'
import { Checkbox } from './ui/Checkbox'
import { ConfirmDialog } from './ui/ConfirmDialog'
import { Select } from './ui/Select'
import { TextField } from './ui/TextField'

// Account → Sequences (#548): the outreach sequences a deal can be started on.
// A running sequence keeps its own copy, so editing or deleting one here never
// changes a deal that is already in it.
export function SequenceTemplates({ api }: { api: Api }) {
  const { data, error, isPending } = useQuery(templatesQuery(api))
  const [editing, setEditing] = useState<SequenceTemplateRead | 'new' | null>(null)
  const [removing, setRemoving] = useState<SequenceTemplateRead | null>(null)

  if (editing) {
    return (
      <TemplateForm
        api={api}
        template={editing === 'new' ? null : editing}
        onDone={() => setEditing(null)}
      />
    )
  }

  return (
    <>
      <section className="panel">
        <div className="panel-body">
          {isPending ? (
            <p className="muted">Loading…</p>
          ) : error ? (
            <p className="form-error">{error.message}</p>
          ) : data.items.length === 0 ? (
            <p className="muted">No sequences yet.</p>
          ) : (
            <ul className="rows">
              {data.items.map((t) => (
                <li key={t.id} className="token-row" data-status="active">
                  <div className="token-info">
                    <strong>{t.name}</strong>
                    <span className="muted">
                      {t.steps.length} {t.steps.length === 1 ? 'step' : 'steps'} ·{' '}
                      {t.end_action === 'lost'
                        ? `then lost, revisit in ${t.end_revisit_days} days`
                        : 'then nothing happens to the deal'}
                    </span>
                  </div>
                  <Button variant="quiet" onPress={() => setEditing(t)} aria-label={`Edit ${t.name}`}>
                    Edit
                  </Button>
                  <Button variant="quiet" onPress={() => setRemoving(t)} aria-label={`Delete ${t.name}`}>
                    Delete
                  </Button>
                </li>
              ))}
            </ul>
          )}
        </div>
      </section>
      <div className="form-actions">
        <Button onPress={() => setEditing('new')}>New sequence</Button>
      </div>
      <DeleteDialog api={api} template={removing} onClose={() => setRemoving(null)} />
    </>
  )
}

function DeleteDialog({
  api,
  template,
  onClose,
}: {
  api: Api
  template: SequenceTemplateRead | null
  onClose: () => void
}) {
  const queryClient = useQueryClient()
  const remove = useMutation({
    mutationFn: (id: string) => deleteTemplate(api, id),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ['sequences'] })
      onClose()
    },
  })
  return (
    <ConfirmDialog
      title="Delete sequence"
      isOpen={template !== null}
      onOpenChange={(open) => {
        if (!open) {
          remove.reset()
          onClose()
        }
      }}
      onConfirm={() => template && remove.mutate(template.id)}
      confirmLabel="Delete"
      pendingLabel="Deleting…"
      pending={remove.isPending}
      error={remove.error}
    >
      <p>
        <strong>{template?.name}</strong> can no longer be started. Deals already running it carry on with their own
        copy.
      </p>
    </ConfirmDialog>
  )
}

// The text fields work on strings; the days field is checked on save.
type Draft = { days: string; step: SequenceStep }

function TemplateForm({
  api,
  template,
  onDone,
}: {
  api: Api
  template: SequenceTemplateRead | null
  onDone: () => void
}) {
  const queryClient = useQueryClient()
  const [name, setName] = useState(template?.name ?? '')
  const [drafts, setDrafts] = useState<Draft[]>(() =>
    (template?.steps ?? [emptyStep()]).map((step) => ({ days: String(step.offset_days), step })),
  )
  const [endAction, setEndAction] = useState<EndAction>(template?.end_action ?? 'none')
  const [revisit, setRevisit] = useState(String(template?.end_revisit_days ?? DEFAULT_REVISIT_DAYS))
  const [problem, setProblem] = useState<string | null>(null)

  const save = useMutation({
    mutationFn: (body: Parameters<typeof createTemplate>[1]) =>
      template ? updateTemplate(api, template.id, body, template.version) : createTemplate(api, body),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ['sequences'] })
      onDone()
    },
  })

  const change = (index: number, patch: Partial<Draft> | { step: Partial<SequenceStep> }) =>
    setDrafts((all) =>
      all.map((d, i) => {
        if (i !== index) return d
        if ('step' in patch) return { ...d, step: { ...d.step, ...patch.step } }
        return { ...d, ...patch }
      }),
    )
  const move = (index: number, by: -1 | 1) =>
    setDrafts((all) => {
      const next = [...all]
      const to = index + by
      if (to < 0 || to >= next.length) return all
      ;[next[index], next[to]] = [next[to], next[index]]
      return next
    })

  const submit = () => {
    const trimmed = name.trim()
    if (!trimmed) return setProblem('Enter a name.')
    const steps: SequenceStep[] = []
    for (const [i, d] of drafts.entries()) {
      const days = Number(d.days)
      if (!Number.isInteger(days) || days < 0 || days > 365)
        return setProblem(`Step ${i + 1}: days must be a whole number from 0 to 365.`)
      if (!d.step.title.trim()) return setProblem(`Step ${i + 1}: enter a task title.`)
      steps.push({
        ...d.step,
        offset_days: days,
        title: d.step.title.trim(),
        note: d.step.note?.trim() || null,
        only_if_previous_done: i > 0 && d.step.only_if_previous_done,
      })
    }
    const revisitDays = Number(revisit)
    if (endAction === 'lost' && (!Number.isInteger(revisitDays) || revisitDays < 1 || revisitDays > 3650))
      return setProblem('Revisit days must be a whole number from 1 to 3650.')
    setProblem(null)
    save.mutate({
      name: trimmed,
      steps,
      end_action: endAction,
      end_revisit_days: endAction === 'lost' ? revisitDays : (template?.end_revisit_days ?? DEFAULT_REVISIT_DAYS),
    })
  }

  return (
    <section className="panel">
      <div className="panel-header">
        <h2>{template ? `Edit ${template.name}` : 'New sequence'}</h2>
      </div>
      <div className="panel-body">
        <form
          className="form"
          noValidate
          onSubmit={(e) => {
            e.preventDefault()
            submit()
          }}
        >
          <TextField label="Name" value={name} onChange={setName} autoComplete="off" />
          <p className="muted small">
            Each step becomes a task for you when it is its turn, due the given days after the step before it was
            finished. Titles may use {PLACEHOLDERS.join(', ')}. Nothing is sent automatically.
          </p>
          <ol className="sequence-steps">
            {drafts.map((d, i) => (
              <li key={i} className="panel sequence-step" aria-label={`Step ${i + 1}`}>
                <strong>Step {i + 1}</strong>
                <div className="sequence-step-fields">
                  <TextField
                    label={`Days after ${i === 0 ? 'the start' : 'the step before'} (step ${i + 1})`}
                    value={d.days}
                    onChange={(days) => change(i, { days })}
                    inputMode="numeric"
                  />
                  <Select
                    label={`Channel (step ${i + 1})`}
                    options={channelOptions}
                    value={d.step.channel}
                    onChange={(channel) => channel && change(i, { step: { channel } })}
                  />
                </div>
                <TextField
                  label={`Task title (step ${i + 1})`}
                  value={d.step.title}
                  onChange={(title) => change(i, { step: { title } })}
                />
                <TextField
                  label={`Note (step ${i + 1})`}
                  value={d.step.note ?? ''}
                  onChange={(note) => change(i, { step: { note } })}
                  rows={2}
                />
                {i > 0 && (
                  <Checkbox
                    isSelected={d.step.only_if_previous_done}
                    onChange={(only_if_previous_done) => change(i, { step: { only_if_previous_done } })}
                  >
                    Only if the step before was done, not skipped
                  </Checkbox>
                )}
                <div className="form-actions">
                  <Button variant="quiet" onPress={() => move(i, -1)} isDisabled={i === 0} aria-label={`Move step ${i + 1} up`}>
                    Up
                  </Button>
                  <Button
                    variant="quiet"
                    onPress={() => move(i, 1)}
                    isDisabled={i === drafts.length - 1}
                    aria-label={`Move step ${i + 1} down`}
                  >
                    Down
                  </Button>
                  <Button
                    variant="quiet"
                    onPress={() => setDrafts((all) => all.filter((_, j) => j !== i))}
                    isDisabled={drafts.length === 1}
                    aria-label={`Remove step ${i + 1}`}
                  >
                    Remove
                  </Button>
                </div>
                <span className="muted small">{channelLabel(d.step.channel)}</span>
              </li>
            ))}
          </ol>
          <div className="form-actions">
            <Button
              variant="quiet"
              onPress={() => setDrafts((all) => [...all, { days: '7', step: emptyStep() }])}
              isDisabled={drafts.length >= MAX_STEPS}
            >
              Add step
            </Button>
          </div>

          <Select
            label="After the last step"
            options={endActionOptions}
            value={endAction}
            onChange={(v) => v && setEndAction(v)}
          />
          {endAction === 'lost' && (
            <TextField
              label="Revisit after (days)"
              value={revisit}
              onChange={setRevisit}
              inputMode="numeric"
              description="The deal shows up in the briefing again then."
            />
          )}

          {(problem || save.error) && (
            <p className="form-error" role="alert">
              {problem ?? save.error?.message}
            </p>
          )}
          <div className="form-actions">
            <Button variant="quiet" onPress={onDone}>
              Cancel
            </Button>
            <Button type="submit" isDisabled={save.isPending}>
              {save.isPending ? 'Saving…' : 'Save'}
            </Button>
          </div>
        </form>
      </div>
    </section>
  )
}
