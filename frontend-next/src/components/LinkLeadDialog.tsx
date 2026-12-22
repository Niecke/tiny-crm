import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useRouteContext } from '@tanstack/react-router'
import { useState } from 'react'
import type { LeadRead } from '../api/types'
import { invalidateAfterPromote, leadMatchesQuery, linkLead, matchedByLabel } from '../leads'
import { OrganizationPicker } from './RecordPickers'
import { Button } from './ui/Button'
import { Modal } from './ui/Modal'

// "Link to organization": point this candidate at an organization that already
// exists (#568). Nothing is created. Organizations that look like the same
// company are suggested with the reason; any other can be searched for.
export function LinkLeadDialog({
  lead,
  isOpen,
  onOpenChange,
  onLinked,
}: {
  lead: LeadRead
  isOpen: boolean
  onOpenChange: (isOpen: boolean) => void
  onLinked: (lead: LeadRead) => void
}) {
  const { api } = useRouteContext({ from: '/_authed' })
  const queryClient = useQueryClient()
  const matches = useQuery({ ...leadMatchesQuery(api, lead.id), enabled: isOpen })
  // One of the two is set: choosing in one clears the other.
  const [suggested, setSuggested] = useState('')
  const [searched, setSearched] = useState<string | null>(null)
  const [pickerKey, setPickerKey] = useState(0)

  const [wasOpen, setWasOpen] = useState(isOpen)
  if (wasOpen !== isOpen) {
    setWasOpen(isOpen)
    if (isOpen) {
      setSuggested('')
      setSearched(null)
      setPickerKey((k) => k + 1)
    }
  }

  const choice = searched ?? suggested
  const link = useMutation({
    mutationFn: () => linkLead(api, lead.id, choice),
    onSuccess: async (result) => {
      await invalidateAfterPromote(queryClient)
      onLinked(result)
    },
  })

  const chooseSuggestion = (id: string) => {
    setSuggested(id)
    setSearched(null)
    setPickerKey((k) => k + 1)
  }

  return (
    <Modal title={`Link ${lead.company_name}`} isOpen={isOpen} onOpenChange={onOpenChange}>
      <p>Links this lead to an organization you already have. No organization or deal is created.</p>

      {matches.data && matches.data.length > 0 && (
        <fieldset className="notice duplicate-warning">
          <legend>Looks like:</legend>
          {matches.data.map((m) => (
            <label key={m.id}>
              <input
                type="radio"
                name="organization"
                checked={suggested === m.id && !searched}
                disabled={m.do_not_contact}
                onChange={() => chooseSuggestion(m.id)}
              />{' '}
              {m.name}
              <span className="small"> · {matchedByLabel(m)}</span>
              {m.do_not_contact && <span className="small"> · do not contact</span>}
            </label>
          ))}
        </fieldset>
      )}

      <OrganizationPicker
        key={pickerKey}
        label="Or search for another organization"
        value={searched}
        onChange={(id) => {
          setSearched(id)
          if (id) setSuggested('')
        }}
      />

      {link.error && (
        <p className="form-error" role="alert">
          {link.error.message}
        </p>
      )}
      <div className="form-actions">
        <Button variant="quiet" onPress={() => onOpenChange(false)}>
          Cancel
        </Button>
        <Button onPress={() => link.mutate()} isDisabled={!choice || link.isPending}>
          {link.isPending ? 'Linking…' : 'Link'}
        </Button>
      </div>
    </Modal>
  )
}
