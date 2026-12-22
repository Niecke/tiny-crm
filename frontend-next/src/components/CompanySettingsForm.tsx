import { zodResolver } from '@hookform/resolvers/zod'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { type ReactNode, useState } from 'react'
import { useForm } from 'react-hook-form'
import { z } from 'zod'
import type { Api } from '../api/client'
import type { CompanySettingsRead } from '../api/types'
import { meQuery } from '../auth'
import {
  companySettingsQuery,
  notice,
  optionalLine,
  optionalUrl,
  requiredLine,
  saveCompanySettings,
  showFieldErrors,
} from '../letterSender'
import { Button } from './ui/Button'
import { FormTextField } from './ui/FormTextField'

const formSchema = z.object({
  firma: requiredLine,
  firmeninhaber: optionalLine,
  tagline: requiredLine,
  adresse_zeile1: requiredLine,
  adresse_zeile2: requiredLine,
  ort_kurz: requiredLine,
  web: requiredLine,
  gisa: requiredLine,
  fn: requiredLine,
  gericht: requiredLine,
  datenschutz_url: optionalUrl,
  datenschutz_hinweis: notice,
  datenschutz_hinweis_en: notice,
})

type FormValues = z.infer<typeof formSchema>

const REQUIRED = [
  ['tagline', 'Tagline'],
  ['adresse_zeile1', 'Address line 1'],
  ['adresse_zeile2', 'Address line 2'],
  ['ort_kurz', 'Short place (return line)'],
  ['web', 'Website'],
  ['gisa', 'GISA number'],
  ['fn', 'Register number'],
  ['gericht', 'Register court'],
] as const

const formValues = (data: CompanySettingsRead | null): FormValues => ({
  firma: data?.firma ?? '',
  firmeninhaber: data?.firmeninhaber ?? '',
  tagline: data?.tagline ?? '',
  adresse_zeile1: data?.adresse_zeile1 ?? '',
  adresse_zeile2: data?.adresse_zeile2 ?? '',
  ort_kurz: data?.ort_kurz ?? '',
  web: data?.web ?? '',
  gisa: data?.gisa ?? '',
  fn: data?.fn ?? '',
  gericht: data?.gericht ?? '',
  datenschutz_url: data?.datenschutz_url ?? '',
  datenschutz_hinweis: data?.datenschutz_hinweis ?? '',
  datenschutz_hinweis_en: data?.datenschutz_hinweis_en ?? '',
})

// The company data printed on every letter (#591). The endpoints are for
// superusers, so anyone else gets a note and no request is sent.
export function CompanySettings({ api, cancel }: { api: Api; cancel: ReactNode }) {
  const me = useQuery(meQuery(api))
  if (me.isPending) return <p className="muted">Loading…</p>
  if (me.error) return <p className="form-error">{me.error.message}</p>
  if (!me.data.is_superuser) return <p className="muted">Only an admin can change the company data.</p>
  return <Loaded api={api} cancel={cancel} />
}

function Loaded({ api, cancel }: { api: Api; cancel: ReactNode }) {
  const { data, error, isPending } = useQuery(companySettingsQuery(api))
  if (isPending) return <p className="muted">Loading…</p>
  if (error) return <p className="form-error">{error.message}</p>
  return <CompanySettingsForm api={api} data={data} cancel={cancel} />
}

export function CompanySettingsForm({
  api,
  data,
  cancel,
}: {
  api: Api
  data: CompanySettingsRead | null
  cancel: ReactNode
}) {
  const queryClient = useQueryClient()
  const { control, handleSubmit, reset, setError } = useForm<FormValues>({
    resolver: zodResolver(formSchema),
    defaultValues: formValues(data),
  })
  const [onFields, setOnFields] = useState(false)

  const mutation = useMutation({
    mutationFn: (values: FormValues) => saveCompanySettings(api, values),
    onMutate: () => setOnFields(false),
    onError: (error) => setOnFields(showFieldErrors(error, setError)),
    onSuccess: (saved) => {
      queryClient.setQueryData(companySettingsQuery(api).queryKey, saved)
      reset(formValues(saved))
    },
  })

  return (
    <form className="panel form" onSubmit={handleSubmit((values) => mutation.mutate(values))} noValidate>
      <FormTextField control={control} name="firma" label="Company name" />
      <FormTextField
        control={control}
        name="firmeninhaber"
        label="Owner"
        description="Printed in the footer. Empty: left out."
      />
      {REQUIRED.map(([name, label]) => (
        <FormTextField key={name} control={control} name={name} label={label} />
      ))}

      <fieldset className="form-section">
        <legend>Privacy notice</legend>
        <FormTextField
          control={control}
          name="datenschutz_url"
          label="Link"
          type="url"
          description="Empty: the built-in link."
        />
        <FormTextField
          control={control}
          name="datenschutz_hinweis"
          label="German text"
          rows={6}
          description="Empty: the built-in text."
        />
        <FormTextField
          control={control}
          name="datenschutz_hinweis_en"
          label="English text"
          rows={6}
          description="Empty: the built-in text."
        />
      </fieldset>

      {mutation.error && !onFields && (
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
