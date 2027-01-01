import { formatDay, localDay } from '../format'
import { sequenceNotice } from '../sequences'
import type { useTaskActions } from '../tasks'
import { Button } from './ui/Button'

// What the last tick or snooze on a list did. It lives above the list, because
// the row it is about is usually gone.
export function TaskNotices({ done, snooze }: ReturnType<typeof useTaskActions>) {
  const { completed, repeated, sequence } = done
  const again = repeated && `Repeated: “${repeated.title}” is due again ${formatDay(localDay(repeated.due))}.`
  return (
    <>
      {completed ? (
        <p className="notice" role="status">
          “{completed.title}” is done. {again}{' '}
          <Button variant="quiet" className="link-button" onPress={done.undo} isDisabled={done.pendingId !== undefined}>
            Undo
          </Button>
        </p>
      ) : (
        again && (
          <p className="notice" role="status">
            {again}
          </p>
        )
      )}
      {sequence && (
        <p className="notice" role="status">
          {sequenceNotice(sequence)}
        </p>
      )}
      {snooze.snoozed && (
        <p className="notice" role="status">
          “{snooze.snoozed.title}” is snoozed to {formatDay(snooze.snoozed.day)}.
        </p>
      )}
      {done.error && (
        <p className="form-error" role="alert">
          Could not update the task: {done.error.message}
        </p>
      )}
      {snooze.error && (
        <p className="form-error" role="alert">
          Could not snooze the task: {snooze.error.message}
        </p>
      )}
    </>
  )
}
