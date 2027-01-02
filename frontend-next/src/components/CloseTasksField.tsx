import { useId } from 'react'
import type { TaskRead } from '../api/types'
import { formatDay, localDay } from '../format'
import { recurrenceLabel } from '../tasks'
import { Checkbox } from './ui/Checkbox'

const day = (iso: string) => formatDay(localDay(iso))

function describe(task: TaskRead): string | undefined {
  const repeats = recurrenceLabel(task, day)
  const parts = [
    task.due_date ? `Due ${day(task.due_date)}` : null,
    repeats && `${repeats}; completing it creates the next one unless the series has ended`,
  ].filter(Boolean)
  return parts.join(' · ') || undefined
}

// A deal's open tasks, to tick off along with winning or losing it (#696).
export function CloseTasksField({
  tasks,
  total,
  selected,
  onChange,
}: {
  tasks: TaskRead[]
  total: number
  selected: ReadonlySet<string>
  onChange: (selected: Set<string>) => void
}) {
  const labelId = useId()
  if (tasks.length === 0) return null
  const toggle = (id: string, checked: boolean) => {
    const next = new Set(selected)
    if (checked) next.add(id)
    else next.delete(id)
    onChange(next)
  }
  return (
    <div role="group" aria-labelledby={labelId} className="close-tasks">
      <span id={labelId} className="field-label">
        Complete open tasks
      </span>
      {tasks.map((task) => (
        <Checkbox
          key={task.id}
          isSelected={selected.has(task.id)}
          onChange={(checked) => toggle(task.id, checked)}
          description={describe(task)}
        >
          {task.title}
        </Checkbox>
      ))}
      {total > tasks.length && (
        <p className="muted">
          Showing {tasks.length} of {total} open tasks; the rest stay open.
        </p>
      )}
    </div>
  )
}
