import { useState } from 'react'
import { Menu, MenuItem, MenuTrigger, Popover } from 'react-aria-components'
import { formatDay } from '../format'
import { snoozeDays } from '../tasks'
import { Button } from './ui/Button'
import { DatePicker } from './ui/DatePicker'
import { Modal } from './ui/Modal'

// Puts an open task off to another day without opening it.
export function TaskSnooze({
  title,
  due,
  isDisabled,
  onSnooze,
}: {
  title: string
  due: string | null | undefined
  isDisabled?: boolean
  onSnooze: (day: string) => void
}) {
  const [isPicking, setPicking] = useState(false)
  return (
    <>
      <MenuTrigger>
        <Button variant="quiet" className="task-snooze" aria-label={`Snooze “${title}”`} isDisabled={isDisabled}>
          Snooze
        </Button>
        <Popover className="popover menu-popover">
          <SnoozeMenu due={due} onSnooze={onSnooze} onPick={() => setPicking(true)} />
        </Popover>
      </MenuTrigger>
      <Modal title={`Snooze “${title}”`} isOpen={isPicking} onOpenChange={setPicking}>
        <PickDay
          onCancel={() => setPicking(false)}
          onPick={(day) => {
            setPicking(false)
            onSnooze(day)
          }}
        />
      </Modal>
    </>
  )
}

// Its own component so the days are worked out when the menu opens.
function SnoozeMenu({
  due,
  onSnooze,
  onPick,
}: {
  due: string | null | undefined
  onSnooze: (day: string) => void
  onPick: () => void
}) {
  const [now] = useState(() => new Date())
  const days = snoozeDays(due, now)
  const presets = [
    { id: 'tomorrow', label: 'Tomorrow', day: days.tomorrow },
    { id: 'nextMonday', label: 'Next Monday', day: days.nextMonday },
    { id: 'nextWeek', label: '+1 week', day: days.nextWeek },
  ]
  return (
    <Menu
      className="listbox"
      onAction={(key) => {
        const preset = presets.find((p) => p.id === key)
        if (preset) onSnooze(preset.day)
        else onPick()
      }}
    >
      {presets.map((p) => (
        <MenuItem key={p.id} id={p.id} className="listbox-item" textValue={p.label}>
          {p.label}
          <span className="snooze-day">{formatDay(p.day)}</span>
        </MenuItem>
      ))}
      <MenuItem id="pick" className="listbox-item">
        Pick a date…
      </MenuItem>
    </Menu>
  )
}

// Mounted with the dialog, so it starts empty each time.
function PickDay({ onPick, onCancel }: { onPick: (day: string) => void; onCancel: () => void }) {
  const [day, setDay] = useState('')
  const [{ tomorrow }] = useState(() => snoozeDays(null, new Date()))
  const isValid = day >= tomorrow
  return (
    <form
      className="quick-form"
      onSubmit={(e) => {
        e.preventDefault()
        if (isValid) onPick(day)
      }}
    >
      <DatePicker label="Due date" value={day} onChange={setDay} minValue={tomorrow} />
      <div className="form-actions">
        <Button variant="quiet" onPress={onCancel}>
          Cancel
        </Button>
        <Button type="submit" isDisabled={!isValid}>
          Snooze
        </Button>
      </div>
    </form>
  )
}
