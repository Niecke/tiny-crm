import { zodResolver } from '@hookform/resolvers/zod'
import { queryOptions, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useForm } from 'react-hook-form'
import { z } from 'zod'
import { type Api, unwrap } from '../api/client'
import type { CardLimitsRead } from '../api/types'
import { meQuery } from '../auth'
import { Button } from './ui/Button'
import { FormTextField } from './ui/FormTextField'

const cardLimitsQuery = (api: Api) =>
  queryOptions({
    queryKey: ['card-limits'],
    queryFn: () => unwrap(api.GET('/admin/card-limits')),
  })

// The server's bounds, so a wrong number is named at its field.
const count = (max: number) =>
  z
    .string()
    .trim()
    .refine((v) => /^\d+$/.test(v) && Number(v) >= 1 && Number(v) <= max, `A whole number from 1 to ${max}.`)

const formSchema = z.object({
  scans_per_window: count(1000),
  imports_per_window: count(1000),
  max_waiting_scans: count(100),
})

type FormValues = z.infer<typeof formSchema>

const formValues = (data: CardLimitsRead): FormValues => ({
  scans_per_window: String(data.scans_per_window),
  imports_per_window: String(data.imports_per_window),
  max_waiting_scans: String(data.max_waiting_scans),
})

const windowLabel = (seconds: number) => {
  const [n, unit] = seconds % 60 === 0 ? [seconds / 60, 'minute'] : [seconds, 'second']
  return `${n} ${unit}${n === 1 ? '' : 's'}`
}

// The limits on business-card scanning (#630), for the whole installation. The
// endpoints are for superusers, so for anyone else there is no section and no
// request.
export function CardLimits({ api }: { api: Api }) {
  const me = useQuery(meQuery(api))
  return me.data?.is_superuser ? <Panel api={api} /> : null
}

function Panel({ api }: { api: Api }) {
  const { data, error, isPending } = useQuery(cardLimitsQuery(api))

  return (
    <section className="panel" aria-labelledby="card-limits-heading">
      <div className="panel-header">
        <h2 id="card-limits-heading">Business card limits</h2>
      </div>
      {isPending ? (
        <p className="panel-body muted">Loading…</p>
      ) : data ? (
        <CardLimitsForm api={api} data={data} />
      ) : (
        <p className="panel-body form-error">{error.message}</p>
      )}
    </section>
  )
}

function CardLimitsForm({ api, data }: { api: Api; data: CardLimitsRead }) {
  const queryClient = useQueryClient()
  const { control, handleSubmit, reset, formState } = useForm<FormValues>({
    resolver: zodResolver(formSchema),
    defaultValues: formValues(data),
  })

  const mutation = useMutation({
    mutationFn: (values: FormValues) =>
      unwrap(
        api.PUT('/admin/card-limits', {
          body: {
            scans_per_window: Number(values.scans_per_window),
            imports_per_window: Number(values.imports_per_window),
            max_waiting_scans: Number(values.max_waiting_scans),
          },
        }),
      ),
    onSuccess: (saved) => {
      queryClient.setQueryData(cardLimitsQuery(api).queryKey, saved)
      reset(formValues(saved))
    },
  })

  const window = windowLabel(data.window_seconds)
  const { isDirty } = formState

  return (
    <form className="panel-body form" onSubmit={handleSubmit((values) => mutation.mutate(values))} noValidate>
      <FormTextField
        control={control}
        name="scans_per_window"
        label="Card scans"
        inputMode="numeric"
        description={`Per user in ${window}.`}
      />
      <FormTextField
        control={control}
        name="imports_per_window"
        label="Card imports"
        inputMode="numeric"
        description={`Per user in ${window}.`}
      />
      <FormTextField
        control={control}
        name="max_waiting_scans"
        label="Scans waiting to be read"
        inputMode="numeric"
        description="Per user at any one time."
      />

      {mutation.error && (
        <p className="form-error" role="alert">
          {mutation.error.message}
        </p>
      )}
      {mutation.isSuccess && !mutation.isPending && !isDirty && (
        <p className="muted" role="status">
          Saved.
        </p>
      )}

      <div className="form-actions">
        <Button type="submit" isDisabled={mutation.isPending}>
          {mutation.isPending ? 'Saving…' : 'Save'}
        </Button>
      </div>
    </form>
  )
}
