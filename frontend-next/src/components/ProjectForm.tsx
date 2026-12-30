import { zodResolver } from '@hookform/resolvers/zod'
import { useQuery } from '@tanstack/react-query'
import { useRouteContext } from '@tanstack/react-router'
import type { ReactNode } from 'react'
import { Controller, useForm } from 'react-hook-form'
import { z } from 'zod'
import type { ProjectRead } from '../api/types'
import { dealQuery } from '../deals'
import { DealPicker } from './RecordPickers'
import { Button } from './ui/Button'
import { DatePicker } from './ui/DatePicker'
import { FormTextField } from './ui/FormTextField'
import { MarkdownField } from './ui/MarkdownField'

const formSchema = z
  .object({
    name: z.string().trim().min(1, 'Name is required.'),
    description: z.string().trim(),
    start_date: z.string().min(1, 'When does it start?'),
    end_date: z.string(),
    deal_id: z.string().nullable(),
  })
  .refine((v) => !v.end_date || !v.start_date || v.end_date >= v.start_date, {
    path: ['end_date'],
    message: 'Cannot end before it starts.',
  })

type FormValues = z.infer<typeof formSchema>

// Name, description, dates and the deal that paid for it (#119). The link
// lists (contacts, tasks, documents) are managed on the project's page, not
// here, so saving the form never touches them.
export type ProjectFields = {
  name: string
  description: string | null
  start_date: string
  end_date: string | null
  deal_id: string | null
}

export function ProjectForm({
  initial,
  prefill,
  dealTitle,
  onSubmit,
  submitLabel,
  pending,
  error,
  cancel,
}: {
  initial?: ProjectRead
  // A new project started from a deal: the deal, and its title as the name.
  prefill?: { name?: string; deal_id?: string }
  // What the picker calls the deal, where the caller already knows: a deal that
  // is only proposed so far has no record to fetch.
  dealTitle?: string
  onSubmit: (fields: ProjectFields) => void
  submitLabel: string
  pending: boolean
  error: Error | null
  cancel: ReactNode
}) {
  const { api } = useRouteContext({ from: '/_authed' })
  const initialDealId = initial ? (initial.deal_id ?? null) : (prefill?.deal_id ?? null)
  // The picker shows the chosen deal by its title, which the project does not
  // carry. It waits for it, so it never starts out naming the wrong deal.
  const fetchDeal = initialDealId != null && dealTitle === undefined
  const initialDeal = useQuery({ ...dealQuery(api, initialDealId ?? ''), enabled: fetchDeal })
  const { control, handleSubmit } = useForm<FormValues>({
    resolver: zodResolver(formSchema),
    defaultValues: {
      name: initial?.name ?? prefill?.name ?? '',
      description: initial?.description ?? '',
      start_date: initial?.start_date ?? '',
      end_date: initial?.end_date ?? '',
      deal_id: initialDealId,
    },
  })

  return (
    <form
      className="panel form"
      onSubmit={handleSubmit((v) =>
        onSubmit({
          name: v.name,
          // Sent as null when emptied, so an edit clears it — the Flutter form
          // left the old description in place.
          description: v.description || null,
          start_date: v.start_date,
          end_date: v.end_date || null,
          deal_id: v.deal_id,
        }),
      )}
      noValidate
    >
      <FormTextField control={control} name="name" label="Name" autoFocus />
      <Controller
        control={control}
        name="description"
        render={({ field }) => (
          <MarkdownField
            label="Description"
            value={field.value}
            onChange={field.onChange}
            onBlur={field.onBlur}
            inputRef={field.ref}
            rows={6}
          />
        )}
      />
      <div className="form-row">
        <Controller
          control={control}
          name="start_date"
          render={({ field, fieldState }) => (
            <DatePicker label="Start" value={field.value} onChange={field.onChange} errorMessage={fieldState.error?.message} />
          )}
        />
        <Controller
          control={control}
          name="end_date"
          render={({ field, fieldState }) => (
            <DatePicker
              label="End"
              value={field.value}
              onChange={field.onChange}
              description="Optional."
              errorMessage={fieldState.error?.message}
            />
          )}
        />
      </div>
      {!fetchDeal || !initialDeal.isPending ? (
        <Controller
          control={control}
          name="deal_id"
          render={({ field }) => (
            <DealPicker
              value={field.value}
              onChange={field.onChange}
              initialLabel={dealTitle ?? initialDeal.data?.title}
              label="Deal"
              placeholder="The deal that paid for it, if any"
            />
          )}
        />
      ) : (
        <p className="muted">Loading the deal…</p>
      )}

      {error && (
        <p className="form-error" role="alert">
          {error.message}
        </p>
      )}

      <div className="form-actions">
        {cancel}
        <Button type="submit" isDisabled={pending}>
          {pending ? 'Saving…' : submitLabel}
        </Button>
      </div>
    </form>
  )
}
