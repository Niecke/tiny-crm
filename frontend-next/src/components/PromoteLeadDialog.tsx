import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useRouteContext } from '@tanstack/react-router'
import { useState } from 'react'
import type { LeadPromoteResult, LeadRead } from '../api/types'
import { invalidateAfterPromote, leadMatchesQuery, promoteLead } from '../leads'
import { Button } from './ui/Button'
import { Modal } from './ui/Modal'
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

  const promote = useMutation({
    mutationFn: () =>
      promoteLead(api, lead.id, {
        deal_title: title.trim() || undefined,
        organization_id: choice || undefined,
      }),
    onSuccess: async (result) => {
      await invalidateAfterPromote(queryClient)
      onPromoted(result)
    },
  })

  return (
    <Modal title={`Promote ${lead.company_name}`} isOpen={isOpen} onOpenChange={onOpenChange}>
      <p>
        This creates {choice ? 'a draft deal at the chosen organization' : 'an organization and a draft deal'} and links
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
              <input type="radio" name="organization" checked={choice === NEW} onChange={() => setChoice(NEW)} /> Create
              new organization
            </label>
            {matches.data.map((m) => (
              <label key={m.id}>
                <input
                  type="radio"
                  name="organization"
                  checked={choice === m.id}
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
