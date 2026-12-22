import { useQuery } from '@tanstack/react-query'
import { useRouteContext } from '@tanstack/react-router'
import { type ReactNode, useState } from 'react'
import { templatesQuery } from '../sequences'
import { Button } from './ui/Button'
import { Select } from './ui/Select'

// "Edit" on an agent's proposal to start a sequence (#548): the deal is fixed,
// the sequence can be changed before approving.
export function SequenceEnrollmentForm({
  dealId,
  dealTitle,
  templateId,
  onSubmit,
  submitLabel,
  pending,
  error,
  cancel,
}: {
  dealId: string
  dealTitle?: string
  templateId: string
  onSubmit: (body: { sequence_template_id: string; deal_id: string }) => void
  submitLabel: string
  pending: boolean
  error: Error | null
  cancel: ReactNode
}) {
  const { api } = useRouteContext({ from: '/_authed' })
  const templates = useQuery(templatesQuery(api))
  const [chosen, setChosen] = useState(templateId)

  return (
    <form
      className="form"
      noValidate
      onSubmit={(e) => {
        e.preventDefault()
        onSubmit({ sequence_template_id: chosen, deal_id: dealId })
      }}
    >
      {dealTitle && (
        <p>
          Deal: <strong>{dealTitle}</strong>
        </p>
      )}
      {templates.error ? (
        <p className="form-error">{templates.error.message}</p>
      ) : (
        <Select
          label="Sequence"
          options={(templates.data?.items ?? []).map((t) => ({ value: t.id, label: t.name }))}
          value={chosen}
          onChange={(v) => v && setChosen(v)}
        />
      )}
      {error && (
        <p className="form-error" role="alert">
          {error.message}
        </p>
      )}
      <div className="form-actions">
        {cancel}
        <Button type="submit" isDisabled={pending || !chosen}>
          {pending ? 'Saving…' : submitLabel}
        </Button>
      </div>
    </form>
  )
}
