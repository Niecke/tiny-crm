import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useRouteContext } from '@tanstack/react-router'
import { useState } from 'react'
import type { ContactRead } from '../api/types'
import { contactQuery, mergeContact } from '../contacts'
import { ContactPicker } from './RecordPickers'
import { Button } from './ui/Button'
import { Modal } from './ui/Modal'

// "Merge duplicate…" on a contact's page (#141): pick the second copy of this
// person, read what will happen, merge. The contact whose page this is is the
// one kept.
export function MergeContactButton({ survivor }: { survivor: ContactRead }) {
  const { api } = useRouteContext({ from: '/_authed' })
  const queryClient = useQueryClient()
  const [open, setOpen] = useState(false)
  const [duplicateId, setDuplicateId] = useState<string | null>(null)
  const isSelf = duplicateId === survivor.id
  const duplicate = useQuery({
    ...contactQuery(api, duplicateId ?? ''),
    enabled: !!duplicateId && !isSelf,
  })

  const merge = useMutation({
    mutationFn: (id: string) => mergeContact(api, survivor.id, id),
    onSuccess: async (merged) => {
      queryClient.setQueryData(contactQuery(api, merged.id).queryKey, merged)
      close()
      // Deals, tasks, interactions, documents and projects all changed hands,
      // and the duplicate left every list: like an archive, refetch what is on
      // screen rather than guess which keys moved.
      await queryClient.invalidateQueries()
    },
  })

  function close() {
    setOpen(false)
    setDuplicateId(null)
    merge.reset()
  }

  const dup = !isSelf && duplicate.data?.id === duplicateId ? duplicate.data : undefined

  return (
    <>
      <Button variant="quiet" onPress={() => setOpen(true)}>
        Merge duplicate…
      </Button>
      <Modal title={`Merge a duplicate into ${survivor.name}`} isOpen={open} onOpenChange={(o) => (o ? setOpen(true) : close())}>
        <ContactPicker
          label="Duplicate"
          value={duplicateId}
          onChange={setDuplicateId}
          errorMessage={isSelf ? 'Pick another contact — this is the one being kept.' : undefined}
        />
        {dup && (
          <p>
            <strong>{dup.name}</strong> will be archived; its deals, tasks, interactions, documents and projects move to{' '}
            <strong>{survivor.name}</strong>, and fields {survivor.name} has empty are filled from it. Restoring{' '}
            {dup.name} later brings the contact back, not its records.
          </p>
        )}
        {merge.error && (
          <p className="form-error" role="alert">
            {merge.error.message}
          </p>
        )}
        <div className="form-actions">
          <Button variant="quiet" onPress={close}>
            Cancel
          </Button>
          <Button onPress={() => dup && merge.mutate(dup.id)} isDisabled={!dup || merge.isPending}>
            {merge.isPending ? 'Merging…' : 'Merge'}
          </Button>
        </div>
      </Modal>
    </>
  )
}
