import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useRouteContext } from '@tanstack/react-router'
import { useState } from 'react'
import type { LeadPromoteResult, LeadRead } from '../api/types'
import { invalidateAfterPromote, leadMatchesQuery, linkLead, matchedByLabel, promoteLead } from '../leads'
import { invalidateSequences, templatesQuery } from '../sequences'
import { Button } from './ui/Button'
import { Modal } from './ui/Modal'
import { Select } from './ui/Select'
import { TextField } from './ui/TextField'

const NEW = 'new'

// "Promote": make this candidate an organization with a draft deal (#534), or
// link it to an organization that is already the same company (#568).
// Organizations that look like the same company are offered, never forced; a
// match by name or Firmenbuch number is preselected as a link without a new deal.
export function PromoteLeadDialog({
  lead,
  isOpen,
  onOpenChange,
  onPromoted,
  onLinked,
}: {
  lead: LeadRead
  isOpen: boolean
  onOpenChange: (isOpen: boolean) => void
  onPromoted: (result: LeadPromoteResult) => void
  onLinked?: (lead: LeadRead) => void
}) {
  const { api } = useRouteContext({ from: '/_authed' })
  const queryClient = useQueryClient()
  const matches = useQuery({
    ...leadMatchesQuery(api, lead.id),
    enabled: isOpen,
  })
  const [title, setTitle] = useState(lead.company_name)
  // An outreach sequence to start on the new deal (#548); none by default.
  const templates = useQuery({ ...templatesQuery(api), enabled: isOpen })
  const [sequenceId, setSequenceId] = useState('')
  // `null` until the user picks: then the preselection of the matches applies.
  const [picked, setPicked] = useState<string | null>(null)

  // A fresh start each time the dialog opens: no stale title or choice.
  const [wasOpen, setWasOpen] = useState(isOpen)
  if (wasOpen !== isOpen) {
    setWasOpen(isOpen)
    if (isOpen) {
      setTitle(lead.company_name)
      setPicked(null)
      setSequenceId('')
    }
  }

  const offered = new Set<string>()
  for (const m of matches.data ?? []) {
    if (!m.do_not_contact) {
      offered.add(`link:${m.id}`)
      offered.add(`use:${m.id}`)
    }
  }
  const preselected = matches.data?.find(
    (m) => !m.do_not_contact && (m.matched_by.includes('name') || m.matched_by.includes('firmenbuch')),
  )
  // A choice that is no longer offered falls back to the default.
  const chosen =
    picked !== null && (picked === NEW || offered.has(picked)) ? picked : preselected ? `link:${preselected.id}` : NEW
  const [mode, orgId] = chosen === NEW ? [NEW, ''] : (chosen.split(':') as ['link' | 'use', string])
  const linking = mode === 'link'

  const promote = useMutation({
    mutationFn: async () => {
      if (linking) return { linked: await linkLead(api, lead.id, orgId) }
      return {
        promoted: await promoteLead(api, lead.id, {
          deal_title: title.trim() || undefined,
          organization_id: orgId || undefined,
          sequence_template_id: sequenceId || undefined,
        }),
      }
    },
    onSuccess: async (result) => {
      await invalidateAfterPromote(queryClient)
      if (result.linked) onLinked?.(result.linked)
      else if (result.promoted) {
        if (sequenceId) await invalidateSequences(queryClient)
        onPromoted(result.promoted)
      }
    },
  })

  return (
    <Modal title={`${linking ? 'Link' : 'Promote'} ${lead.company_name}`} isOpen={isOpen} onOpenChange={onOpenChange}>
      <p>
        {linking
          ? 'This links this lead to the chosen organization. No deal is created.'
          : `This creates ${orgId ? 'a draft deal at the chosen organization' : 'an organization and a draft deal'} and links this lead to it.`}
      </p>
      {!linking && <TextField label="Deal title" value={title} onChange={setTitle} />}

      {matches.error ? (
        <p className="form-error" role="alert">
          Could not check for existing organizations. You can still promote.
        </p>
      ) : (
        matches.data &&
        matches.data.length > 0 && (
          <fieldset className="notice duplicate-warning">
            <legend>Possibly already an organization:</legend>
            {matches.data.map((m) => (
              <div key={m.id} className="match-options">
                {(['link', 'use'] as const).map((kind) => (
                  <label key={kind}>
                    <input
                      type="radio"
                      name="organization"
                      checked={chosen === `${kind}:${m.id}`}
                      disabled={m.do_not_contact}
                      onChange={() => setPicked(`${kind}:${m.id}`)}
                    />{' '}
                    {kind === 'link' ? `Link to ${m.name} (no new deal)` : `Use ${m.name} with a new draft deal`}
                    <span className="small"> · {matchedByLabel(m)}</span>
                    {m.domain && <span className="small"> · {m.domain}</span>}
                    {m.do_not_contact && <span className="small"> · do not contact</span>}
                  </label>
                ))}
              </div>
            ))}
            <label>
              <input type="radio" name="organization" checked={chosen === NEW} onChange={() => setPicked(NEW)} /> Create
              new organization
            </label>
          </fieldset>
        )
      )}

      {!linking && templates.data && templates.data.items.length > 0 && (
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
        <Button onPress={() => promote.mutate()} isDisabled={promote.isPending || matches.isPending}>
          {promote.isPending ? (linking ? 'Linking…' : 'Promoting…') : linking ? 'Link' : 'Promote'}
        </Button>
      </div>
    </Modal>
  )
}
