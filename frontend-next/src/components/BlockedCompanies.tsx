import { zodResolver } from '@hookform/resolvers/zod'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { useForm } from 'react-hook-form'
import { z } from 'zod'
import type { Api } from '../api/client'
import type { LeadBlockCreate, LeadBlockRead } from '../api/types'
import { PAGE_SIZE } from '../contacts'
import { formatDay } from '../format'
import { createLeadBlock, deleteLeadBlock, leadBlocksQuery, reasonLabel, reasonOptions } from '../leadBlocks'
import { todayIso } from '../profiles'
import { Button } from './ui/Button'
import { ConfirmDialog } from './ui/ConfirmDialog'
import { DatePicker } from './ui/DatePicker'
import { FormTextField } from './ui/FormTextField'
import { Pagination } from './ui/Pagination'
import { Select } from './ui/Select'

// The block list page: who must not be written to again, until when it is
// kept, and the form that records an objection (GDPR.md, "An objection arrives").
export function BlockedCompanies({
  api,
  page,
  onPageChange,
}: {
  api: Api
  page: number
  onPageChange: (page: number) => void
}) {
  const { data, error, isPending, isPlaceholderData } = useQuery(leadBlocksQuery(api, page))
  const [removing, setRemoving] = useState<LeadBlockRead | null>(null)

  return (
    <>
      <section className="panel">
        <div className="panel-body">
          {isPending ? (
            <p className="muted">Loading…</p>
          ) : error ? (
            <p className="form-error">{error.message}</p>
          ) : data.items.length === 0 ? (
            <p className="muted">No blocked companies.</p>
          ) : (
            <>
              <ul className="rows">
                {data.items.map((block) => (
                  <li key={block.id} className="token-row" data-status="active">
                    <div className="token-info">
                      <strong>{block.company_name}</strong>
                      <span className="muted">
                        {reasonLabel(block.reason)} · Blocked {formatDay(block.blocked_at)} · Kept until{' '}
                        {formatDay(block.expires_on)}
                        {block.note ? ` · ${block.note}` : ''}
                      </span>
                    </div>
                    <Button variant="quiet" onPress={() => setRemoving(block)} aria-label={`Remove ${block.company_name}`}>
                      Remove
                    </Button>
                  </li>
                ))}
              </ul>
              <Pagination
                page={page}
                pageSize={PAGE_SIZE}
                total={data.total}
                isStale={isPlaceholderData}
                onChange={onPageChange}
              />
            </>
          )}
        </div>
      </section>

      <BlockForm api={api} />
      <RemoveDialog api={api} block={removing} onClose={() => setRemoving(null)} />
    </>
  )
}

const schema = z.object({
  company_name: z.string().trim().min(1, 'Enter the company name.').max(300, 'At most 300 characters.'),
  note: z.string().trim().max(2000, 'At most 2000 characters.'),
})

function BlockForm({ api }: { api: Api }) {
  const queryClient = useQueryClient()
  const [reason, setReason] = useState<LeadBlockCreate['reason']>('objection')
  const [blockedOn, setBlockedOn] = useState(() => todayIso())
  const [pending, setPending] = useState<z.infer<typeof schema> | null>(null)
  const { control, handleSubmit, reset } = useForm<z.infer<typeof schema>>({
    resolver: zodResolver(schema),
    defaultValues: { company_name: '', note: '' },
  })
  const block = useMutation({
    mutationFn: (values: z.infer<typeof schema>) =>
      createLeadBlock(api, {
        company_name: values.company_name,
        reason,
        blocked_on: blockedOn,
        note: values.note || null,
      }),
    onSuccess: async () => {
      // Candidates of the company are gone, and an organization may have been marked.
      await Promise.all(
        [['lead-blocks'], ['leads'], ['organizations']].map((queryKey) => queryClient.invalidateQueries({ queryKey })),
      )
      reset()
      setReason('objection')
      setBlockedOn(todayIso())
      setPending(null)
    },
  })

  return (
    <section className="panel">
      <div className="panel-header">
        <h2>Block a company</h2>
      </div>
      <div className="panel-body">
        <form className="form" onSubmit={handleSubmit((values) => setPending(values))} noValidate>
          <FormTextField control={control} name="company_name" label="Company" autoComplete="off" />
          <Select label="Reason" options={reasonOptions} value={reason} onChange={(v) => v && setReason(v)} />
          <DatePicker label="Date" value={blockedOn} onChange={setBlockedOn} maxValue={todayIso()} />
          <FormTextField control={control} name="note" label="Note" autoComplete="off" />
          <div className="form-actions">
            <Button type="submit" isDisabled={block.isPending || !blockedOn}>
              Block company
            </Button>
          </div>
        </form>
      </div>
      <ConfirmDialog
        title="Block company"
        isOpen={pending !== null}
        onOpenChange={(open) => {
          if (!open) {
            block.reset()
            setPending(null)
          }
        }}
        onConfirm={() => pending && block.mutate(pending)}
        confirmLabel="Block and delete"
        pendingLabel="Blocking…"
        pending={block.isPending}
        error={block.error}
      >
        <p>
          The lead data of <strong>{pending?.company_name}</strong> is deleted for good. If it has an organization, that
          organization stays and is marked “do not contact”. Deals, contacts and documents are not touched.
        </p>
      </ConfirmDialog>
    </section>
  )
}

function RemoveDialog({ api, block, onClose }: { api: Api; block: LeadBlockRead | null; onClose: () => void }) {
  const queryClient = useQueryClient()
  const remove = useMutation({
    mutationFn: (id: string) => deleteLeadBlock(api, id),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ['lead-blocks'] })
      onClose()
    },
  })

  return (
    <ConfirmDialog
      title="Remove block"
      isOpen={block !== null}
      onOpenChange={(open) => {
        if (!open) {
          remove.reset()
          onClose()
        }
      }}
      onConfirm={() => block && remove.mutate(block.id)}
      confirmLabel="Remove"
      pendingLabel="Removing…"
      pending={remove.isPending}
      error={remove.error}
    >
      <p>
        <strong>{block?.company_name}</strong> can become a lead candidate again. Use this for a block entered by
        mistake, not to undo an objection: the deleted lead data does not come back.
      </p>
    </ConfirmDialog>
  )
}
