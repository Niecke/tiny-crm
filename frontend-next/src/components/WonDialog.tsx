import { useState } from 'react'
import type { DealRead } from '../api/types'
import type { OpenTasks } from '../useMoveDeal'
import { CloseTasksField } from './CloseTasksField'
import { Button } from './ui/Button'
import { Modal } from './ui/Modal'

// Asked on the way to Won, only for a deal with open tasks (#696): which of
// them are finished with it. All are, unless unchecked.
export function WonDialog({
  asking,
  onConfirm,
  onCancel,
}: {
  asking: { deal: DealRead; tasks: OpenTasks } | null
  onConfirm: (taskIds: string[]) => void
  onCancel: () => void
}) {
  return (
    <Modal title="Mark as won" isOpen={asking !== null} onOpenChange={(open) => !open && onCancel()}>
      {/* Keyed so the checks start fresh for every deal. */}
      {asking && <WonForm key={asking.deal.id} {...asking} onConfirm={onConfirm} onCancel={onCancel} />}
    </Modal>
  )
}

function WonForm({
  deal,
  tasks,
  onConfirm,
  onCancel,
}: {
  deal: DealRead
  tasks: OpenTasks
  onConfirm: (taskIds: string[]) => void
  onCancel: () => void
}) {
  const [selected, setSelected] = useState(() => new Set(tasks.items.map((t) => t.id)))
  return (
    <form
      className="quick-form"
      onSubmit={(e) => {
        e.preventDefault()
        e.stopPropagation()
        onConfirm([...selected])
      }}
    >
      <p>
        <strong>{deal.title}</strong> moves to Won; its probability goes to 100%.
      </p>
      <CloseTasksField tasks={tasks.items} total={tasks.total} selected={selected} onChange={setSelected} />
      <div className="form-actions">
        <Button variant="quiet" onPress={onCancel}>
          Cancel
        </Button>
        <Button type="submit">Mark as won</Button>
      </div>
    </form>
  )
}
