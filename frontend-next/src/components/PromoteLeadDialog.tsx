import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useRouteContext } from '@tanstack/react-router'
import { useState } from 'react'
import type { LeadPromoteResult, LeadRead } from '../api/types'
import { invalidateAfterPromote, leadMatchesQuery, promoteLead } from '../leads'
import { invalidateSequences, templatesQuery } from '../sequences'
import { Button } from './ui/Button'
import { Modal } from './ui/Modal'
import { Select } from './ui/Select'
import { TextField } from './ui/TextField'

const NEW = ''

// "Promote": make this candidate an organization with a draft deal (#534).
// Organizations that look like the same company are offered, never forced.
export function PromoteLeadDialog({
  lead,
  isOpen,
  onOpenChange,
  onPromoted,
}: {
  lead: LeadRead
  isOpen: boolean
  onOpenChange: (isOpen: boolean) => void
  onPromoted: (result: LeadPromoteResult) => void
}) {
  const { api } = useRouteContext({ from: '/_authed' })
  const queryClient = useQueryClient()
  const matches = useQuery({
    ...leadMatchesQuery(api, lead.id),
    enabled: isOpen,
  })
  const [title, setTitle] = useState(lead.company_name)
  const [choice, setChoice] = useState(NEW)
  // An outreach sequence to start on the new deal (#548); none by default.
  const templates = useQuery({ ...templatesQuery(api), enabled: isOpen })
  const [sequenceId, setSequenceId] = useState('')

  // A fresh start each time the dialog opens: no stale title or choice.
  const [wasOpen, setWasOpen] = useState(isOpen)
  if (wasOpen !== isOpen) {
    setWasOpen(isOpen)
    if (isOpen) {
      setTitle(lead.company_name)
      setChoice(NEW)
      setSequenceId('')
    }
  }
  // A choice that is no longer offered falls back to a new organization.
  const chosen = matches.data?.some((m) => m.id === choice && !m.do_not_contact) ? choice : NEW

  const promote = useMutation({
    mutationFn: () =>
      promoteLead(api, lead.id, {
        deal_title: title.trim() || undefined,
        organization_id: chosen || undefined,
        sequence_template_id: sequenceId || undefined,
      }),
    onSuccess: async (result) => {
      await invalidateAfterPromote(queryClient)
      if (sequenceId) await invalidateSequences(queryClient)
      onPromoted(result)
    },
  })

  return (
    <Modal title={`Promote ${lead.company_name}`} isOpen={isOpen} onOpenChange={onOpenChange}>
      <p>
        This creates {chosen ? 'a draft deal at the chosen organization' : 'an organization and a draft deal'} and links
        this lead to it.
      </p>
      <TextField label="Deal title" value={title} onChange={setTitle} />

      {matches.error ? (
        <p className="form-error" role="alert">
          Could not check for existing organizations. You can still promote.
        </p>
      ) : (
        matches.data &&
        matches.data.length > 0 && (
          <fieldset className="notice duplicate-warning">
            <legend>Possibly already an organization:</legend>
            <label>
              <input type="radio" name="organization" checked={chosen === NEW} onChange={() => setChoice(NEW)} /> Create
              new organization
            </label>
            {matches.data.map((m) => (
              <label key={m.id}>
                <input
                  type="radio"
                  name="organization"
                  checked={chosen === m.id}
                  disabled={m.do_not_contact}
                  onChange={() => setChoice(m.id)}
                />{' '}
                Use {m.name}
                {m.domain && <span className="small"> · {m.domain}</span>}
                {m.do_not_contact && <span className="small"> · do not contact</span>}
              </label>
            ))}
          </fieldset>
        )
      )}

      {templates.data && templates.data.items.length > 0 && (
        <Select
          label="Start sequence"
          emptyLabel="None"
          options={templates.data.items.map((t) => ({ value: t.id, label: t.name }))}
          value={sequenceId}
          onChange={setSequenceId}
        />
      )}

      {promote.error && (
        <p className="form-error" role="alert">
          {promote.error.message}
        </p>
      )}
      <div className="form-actions">
        <Button variant="quiet" onPress={() => onOpenChange(false)}>
          Cancel
        </Button>
        <Button onPress={() => promote.mutate()} isDisabled={promote.isPending}>
          {promote.isPending ? 'Promoting…' : 'Promote'}
        </Button>
      </div>
    </Modal>
  )
}
