import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import type { Api } from '../api/client'
import type { DealRead } from '../api/types'
import { type LostCategory, type LostDetails, lostCategoryOptions } from '../deals'
import { linkedTasksQuery } from '../tasks'
import { CloseTasksField } from './CloseTasksField'
import { Button } from './ui/Button'
import { DatePicker } from './ui/DatePicker'
import { Modal } from './ui/Modal'
import { Select } from './ui/Select'
import { TextField } from './ui/TextField'

// Why a deal was lost, asked on the way to Lost. Every field is optional on
// purpose: an unexplained loss still beats a deal left sitting in negotiation.
export function LostReasonDialog({
  api,
  deal,
  onConfirm,
  onCancel,
}: {
  api: Api
  deal: DealRead | null
  onConfirm: (lost: LostDetails, taskIds: string[]) => void
  onCancel: () => void
}) {
  return (
    <Modal title="Mark as lost" isOpen={deal !== null} onOpenChange={(open) => !open && onCancel()}>
      {/* Keyed so the fields start empty for every deal. */}
      {deal && <LostForm key={deal.id} api={api} deal={deal} onConfirm={onConfirm} onCancel={onCancel} />}
    </Modal>
  )
}

function LostForm({
  api,
  deal,
  onConfirm,
  onCancel,
}: {
  api: Api
  deal: DealRead
  onConfirm: (lost: LostDetails, taskIds: string[]) => void
  onCancel: () => void
}) {
  const [category, setCategory] = useState<LostCategory | ''>('')
  const [revisitAt, setRevisitAt] = useState('')
  const [reason, setReason] = useState('')
  // None checked to start with, so nothing is completed unseen, even when the
  // form is sent before the list arrives.
  const tasks = useQuery({ ...linkedTasksQuery(api, { deal_id: deal.id }, false), staleTime: 0 })
  const openTasks = tasks.data?.items ?? []
  const [selected, setSelected] = useState(() => new Set<string>())
  return (
    <form
      className="quick-form"
      onSubmit={(e) => {
        e.preventDefault()
        e.stopPropagation()
        onConfirm(
          {
            reason: reason.trim(),
            category: category || null,
            revisitAt: revisitAt || null,
          },
          openTasks.filter((t) => selected.has(t.id)).map((t) => t.id),
        )
      }}
    >
      <p>
        <strong>{deal.title}</strong> moves to Lost; its probability goes to 0%.
      </p>
      <div className="form-row">
        <Select
          label="Lost category"
          options={lostCategoryOptions}
          value={category}
          onChange={setCategory}
          emptyLabel="Not filed"
        />
        <DatePicker
          label="Revisit on"
          value={revisitAt}
          onChange={setRevisitAt}
          description="Optional. The briefing brings it back on that day."
        />
      </div>
      <TextField
        label="Why was it lost?"
        value={reason}
        onChange={setReason}
        rows={2}
        autoFocus
        description="Optional. Price, timing, went with someone else…"
      />
      <CloseTasksField tasks={openTasks} total={tasks.data?.total ?? 0} selected={selected} onChange={setSelected} />
      <div className="form-actions">
        <Button variant="quiet" onPress={onCancel}>
          Cancel
        </Button>
        <Button type="submit">Mark as lost</Button>
      </div>
    </form>
  )
}
