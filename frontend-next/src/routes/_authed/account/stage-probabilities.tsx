import { zodResolver } from '@hookform/resolvers/zod'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { createFileRoute, Link } from '@tanstack/react-router'
import { useForm } from 'react-hook-form'
import { z } from 'zod'
import type { StageProbabilityRead } from '../../../api/types'
import { Button } from '../../../components/ui/Button'
import { FormTextField } from '../../../components/ui/FormTextField'
import {
  IN_PLAY,
  invalidateDeals,
  saveStageProbabilities,
  stageLabel,
  stageProbabilitiesQuery,
  stageProbabilityBody,
  stageProbabilityValues,
} from '../../../deals'

export const Route = createFileRoute('/_authed/account/stage-probabilities')({
  component: StageProbabilities,
})

const percentage = z
  .string()
  .trim()
  .refine((v) => /^\d{1,3}$/.test(v) && Number(v) <= 100, 'A whole percentage from 0 to 100.')

const formSchema = z.object(Object.fromEntries(IN_PLAY.map((stage) => [stage, percentage])))

type FormValues = Record<string, string>

// The default win probability per stage in play (#120). A deal with no
// probability of its own is weighted with its stage's default; the default is
// never written into the deal, so changing it here moves every such deal.
function StageProbabilities() {
  const { api } = Route.useRouteContext()
  const { data, error, isPending } = useQuery(stageProbabilitiesQuery(api))

  return (
    <div className="page page-narrow">
      <Link to="/account" className="back-link">
        ← Account
      </Link>
      <header className="page-header">
        <h1>Stage probabilities</h1>
        <p>
          The chance of winning a deal in each stage, used for the weighted pipeline when a deal has no probability of
          its own. A probability typed on a deal always wins. Arithmetic on numbers you chose, not a prediction.
        </p>
      </header>

      {isPending ? (
        <p className="muted">Loading…</p>
      ) : error ? (
        <p className="form-error">{error.message}</p>
      ) : (
        <StageProbabilityForm rows={data} />
      )}
    </div>
  )
}

function StageProbabilityForm({ rows }: { rows: StageProbabilityRead[] }) {
  const { api } = Route.useRouteContext()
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
        <Link to="/account" className="button button-quiet">
          Cancel
        </Link>
        <Button type="submit" isDisabled={mutation.isPending}>
          {mutation.isPending ? 'Saving…' : 'Save'}
        </Button>
      </div>
    </form>
  )
}
