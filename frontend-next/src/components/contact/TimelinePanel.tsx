import { useQuery } from '@tanstack/react-query'
import { Link, useRouteContext } from '@tanstack/react-router'
import { useState } from 'react'
import type { ContactRead, InteractionRead, TaskRead } from '../../api/types'
import { contactTimelineQuery, type TimelineFilters } from '../../contacts'
import type { useToggleHappened } from '../../interactions'
import type { useToggleDone } from '../../tasks'
import { QuickNoteDialog } from '../QuickNote'
import { TimelineFeed } from '../TimelineFeed'
import { Button } from '../ui/Button'
import { Segmented } from '../ui/Segmented'

export function TimelinePanel({
  contact: c,
  type,
  onTypeChange,
  filter,
  taskToggle,
  interactionToggle,
}: {
  contact: ContactRead
  type: string
  onTypeChange: (type: string) => void
  filter: TimelineFilters | undefined
  taskToggle: ReturnType<typeof useToggleDone>
  interactionToggle: ReturnType<typeof useToggleHappened>
}) {
  const { api } = useRouteContext({ from: '/_authed' })
  const [addingNote, setAddingNote] = useState(false)
  const timeline = useQuery(contactTimelineQuery(api, c.id, filter))
  const { toggle, pendingId, error: toggleError } = taskToggle
  const { toggle: toggleInteraction, pendingId: pendingInteraction, error: toggleInteractionError } = interactionToggle

  return (
    <>
      <div className="tab-toolbar">
        <Segmented
          label="Filter timeline"
          options={[
            { value: 'all', label: 'All' },
            { value: 'interaction', label: 'Interactions' },
            { value: 'task', label: 'Tasks' },
            { value: 'deal', label: 'Deals' },
            { value: 'document', label: 'Documents' },
            { value: 'note', label: 'Notes' },
            { value: 'change', label: 'Changes' },
          ]}
          value={type}
          onChange={onTypeChange}
        />
        <Link to="/interactions/new" search={{ contactId: c.id }} className="button button-quiet">
          Log interaction
        </Link>
        <Link
          to="/tasks/new"
          search={{ contactId: c.id, contactName: c.name }}
          className="button button-quiet"
        >
          Add task
        </Link>
        <Button variant="quiet" onPress={() => setAddingNote(true)}>
          Add note
        </Button>
      </div>
      <QuickNoteDialog key={c.id} isOpen={addingNote} onOpenChange={setAddingNote} link={{ contact: c }} />
      {toggleError && (
        <p className="form-error" role="alert">
          Could not update the task: {toggleError.message}
        </p>
      )}
      {toggleInteractionError && (
        <p className="form-error" role="alert">
          Could not update the interaction: {toggleInteractionError.message}
        </p>
      )}
      {timeline.isPending ? (
        <p className="muted">Loading…</p>
      ) : timeline.error ? (
        <p className="form-error">{timeline.error.message}</p>
      ) : (
        <>
          <TimelineFeed
            items={timeline.data.items}
            onToggleTask={(taskId, currentDone) => {
              toggle({ id: taskId, done: currentDone } as TaskRead)
            }}
            onToggleInteraction={(interactionId, currentDone) => {
              toggleInteraction({ id: interactionId, done: currentDone } as InteractionRead)
            }}
            pendingId={pendingId || pendingInteraction}
          />
          {timeline.data.total > timeline.data.items.length && (
            <p className="muted small">
              {timeline.data.total - timeline.data.items.length} older not shown.
            </p>
          )}
        </>
      )}
    </>
  )
}
