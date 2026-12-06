import { zodResolver } from '@hookform/resolvers/zod'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { useForm } from 'react-hook-form'
import { z } from 'zod'
import type { Api } from '../api/client'
import type { StageProbabilityRead } from '../api/types'
import {
  IN_PLAY,
  invalidateDeals,
  saveStageProbabilities,
  stageLabel,
  stageProbabilitiesQuery,
  stageProbabilityBody,
  stageProbabilityValues,
} from '../deals'
import { Button } from './ui/Button'
import { FormTextField } from './ui/FormTextField'

const percentage = z
  .string()
  .trim()
  .refine((v) => /^\d{1,3}$/.test(v) && Number(v) <= 100, 'A whole percentage from 0 to 100.')

const formSchema = z.object(Object.fromEntries(IN_PLAY.map((stage) => [stage, percentage])))

type FormValues = Record<string, string>

// The default win probability per stage in play (#120), one field each.
export function StageProbabilityForm({
  api,
  rows,
  cancel,
}: {
  api: Api
  rows: StageProbabilityRead[]
  cancel: ReactNode
}) {
  const queryClient = useQueryClient()
  const { control, handleSubmit, reset } = useForm<FormValues>({
    resolver: zodResolver(formSchema),
    defaultValues: stageProbabilityValues(rows),
  })

  const mutation = useMutation({
    mutationFn: (values: FormValues) => saveStageProbabilities(api, stageProbabilityBody(values)),
    onSuccess: (saved) => {
      queryClient.setQueryData(stageProbabilitiesQuery(api).queryKey, saved)
      reset(stageProbabilityValues(saved))
      // Every deal without its own probability, and the weighted pipeline, moved.
      void invalidateDeals(queryClient)
      void queryClient.invalidateQueries({ queryKey: ['metrics'] })
    },
  })

  return (
    <form className="panel form" onSubmit={handleSubmit((values) => mutation.mutate(values))} noValidate>
      {rows.map((row) => (
        <FormTextField
          key={row.stage}
          control={control}
          name={row.stage}
          label={`${stageLabel(row.stage)} (%)`}
          inputMode="numeric"
          description={`Starting value ${row.repo_default}%${row.is_default ? '' : ', changed'}.`}
        />
      ))}

      {mutation.error && (
        <p className="form-error" role="alert">
          {mutation.error.message}
        </p>
      )}
      {mutation.isSuccess && !mutation.isPending && (
        <p className="muted" role="status">
          Saved.
        </p>
      )}

      <div className="form-actions">
        {cancel}
        <Button type="submit" isDisabled={mutation.isPending}>
          {mutation.isPending ? 'Saving…' : 'Save'}
        </Button>
      </div>
    </form>
  )
}
