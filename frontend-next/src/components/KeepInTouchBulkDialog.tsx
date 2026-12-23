import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import type { Api } from '../api/client'
import { contactsQuery } from '../contacts'
import { intervalOptions, DEFAULT_INTERVAL_DAYS, useBulkInterval } from '../keepInTouch'
import { Button } from './ui/Button'
import { Modal } from './ui/Modal'
import { Select } from './ui/Select'

// Set the keep-in-touch interval for every contact carrying the chosen tags
// (#551). The server matches on the tags alone: the search box and the other
// filters of the list do not narrow it, and the dialog says so, with how many
// contacts that is.
export function KeepInTouchBulkDialog({
  api,
  tags,
  isOpen,
  onOpenChange,
}: {
  api: Api
  tags: string[]
  isOpen: boolean
  onOpenChange: (isOpen: boolean) => void
}) {
  const [days, setDays] = useState(String(DEFAULT_INTERVAL_DAYS))
  const matching = useQuery({ ...contactsQuery(api, { tags }), enabled: isOpen })
  const bulk = useBulkInterval(api)
  const options = intervalOptions(null)

  return (
    <Modal title="Keep in touch" isOpen={isOpen} onOpenChange={onOpenChange}>
      <p>
        Set the interval for every contact tagged {tags.map((t) => `“${t}”`).join(' and ')}
        {matching.data ? ` — ${matching.data.total} ${matching.data.total === 1 ? 'contact' : 'contacts'}` : ''}. The
        search and the other filters do not apply.
      </p>
      <Select label="Keep in touch" options={options} value={days} onChange={setDays} />
      {bulk.isSuccess && (
        <p role="status">
          {bulk.data.updated === 1 ? '1 contact changed.' : `${bulk.data.updated} contacts changed.`}
        </p>
      )}
      {bulk.error && (
        <p className="form-error" role="alert">
          {bulk.error.message}
        </p>
      )}
      <div className="form-actions">
        <Button variant="quiet" onPress={() => onOpenChange(false)}>
          {bulk.isSuccess ? 'Close' : 'Cancel'}
        </Button>
        <Button
          isDisabled={bulk.isPending}
          onPress={() => bulk.mutate({ tags, keep_in_touch_days: days ? Number(days) : null })}
        >
          {bulk.isPending ? 'Saving…' : 'Set'}
        </Button>
      </div>
    </Modal>
  )
}
