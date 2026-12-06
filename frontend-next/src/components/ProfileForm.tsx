import { zodResolver } from '@hookform/resolvers/zod'
import type { ReactNode } from 'react'
import { Controller, useForm, useWatch } from 'react-hook-form'
import { z } from 'zod'
import type { ProfileCreate, ProfileRead } from '../api/types'
import { statusOptions, typeOptions } from '../profiles'
import { MAX_RECURRENCE_INTERVAL, recurrenceOptions } from '../tasks'
import { ContactPicker, OrganizationPicker } from './RecordPickers'
import { Button } from './ui/Button'
import { DatePicker } from './ui/DatePicker'
import { FormTextField } from './ui/FormTextField'
import { Select } from './ui/Select'

const optional = z.string().trim()

const formSchema = z.object({
  name: z.string().trim().min(1, 'Name is required.'),
  type: z.enum(typeOptions.map((o) => o.value) as [string, ...string[]]),
  status: z.enum(statusOptions.map((o) => o.value) as [string, ...string[]]),
  organization_id: z.string().nullable(),
  contact_id: z.string().nullable(),
  profile_url: optional.refine(
    (v) => v === '' || /^(https?:\/\/)?[^\s/$.?#].[^\s]*$/i.test(v),
    'A web address, like https://www.gulp.de/profile.',
  ),
  login: optional,
  // Up to 12 digits and 2 decimals (schemas/common.py Money); a comma is what
  // a German keyboard types for the point.
  day_rate: optional.refine((v) => v === '' || /^\d{1,12}([.,]\d{1,2})?$/.test(v), 'An amount like 850 or 850.50.'),
  currency: optional.refine((v) => /^[A-Za-z]{3}$/.test(v), 'Three letters, like EUR.'),
  availability: optional,
  last_reviewed_on: z.string(),
  last_contact_on: z.string(),
  recurrence_rule: z.enum(recurrenceOptions.map((o) => o.value) as [string, ...string[]]),
  recurrence_interval: optional.refine(
    (v) => /^\d+$/.test(v) && Number(v) >= 1 && Number(v) <= MAX_RECURRENCE_INTERVAL,
    `A whole number from 1 to ${MAX_RECURRENCE_INTERVAL}.`,
  ),
  notes: optional,
})

type FormInput = z.input<typeof formSchema>
type FormOutput = z.output<typeof formSchema>

// Every field is sent, so clearing one in the form clears it on the record.
const toBody = (v: FormOutput): ProfileCreate => ({
  name: v.name,
  type: v.type as ProfileCreate['type'],
  status: v.status as ProfileCreate['status'],
  organization_id: v.organization_id,
  contact_id: v.contact_id,
  // Stored with a scheme, so it opens.
  profile_url: v.profile_url ? (/^https?:\/\//i.test(v.profile_url) ? v.profile_url : `https://${v.profile_url}`) : null,
  login: v.login || null,
  day_rate: v.day_rate ? v.day_rate.replace(',', '.') : null,
  currency: v.currency.toUpperCase(),
  availability: v.availability || null,
  last_reviewed_on: v.last_reviewed_on || null,
  last_contact_on: v.last_contact_on || null,
  recurrence_rule: v.recurrence_rule as ProfileCreate['recurrence_rule'],
  recurrence_interval: Number(v.recurrence_interval),
  notes: v.notes || null,
})

export function ProfileForm({
  initial,
  onSubmit,
  submitLabel,
  pending,
  error,
  cancel,
}: {
  initial?: ProfileRead
  onSubmit: (body: ProfileCreate) => void
  submitLabel: string
  pending: boolean
  error: Error | null
  cancel: ReactNode
}) {
  const { control, handleSubmit } = useForm<FormInput, unknown, FormOutput>({
    resolver: zodResolver(formSchema),
    defaultValues: {
      name: initial?.name ?? '',
      type: initial?.type ?? 'agency',
      status: initial?.status ?? 'registered',
      organization_id: initial?.organization_id ?? null,
      contact_id: initial?.contact_id ?? null,
      profile_url: initial?.profile_url ?? '',
      login: initial?.login ?? '',
      day_rate: initial?.day_rate != null ? String(initial.day_rate) : '',
      currency: initial?.currency ?? 'EUR',
      availability: initial?.availability ?? '',
      last_reviewed_on: initial?.last_reviewed_on ?? '',
      last_contact_on: initial?.last_contact_on ?? '',
      // Every three months unless said otherwise.
      recurrence_rule: initial?.recurrence_rule ?? 'monthly',
      recurrence_interval: String(initial?.recurrence_interval ?? 3),
      notes: initial?.notes ?? '',
    },
  })
  const rule = useWatch({ control, name: 'recurrence_rule' })
  const units = recurrenceOptions.find((o) => o.value === rule)?.units ?? 'periods'

  return (
    <form className="panel form" onSubmit={handleSubmit((values) => onSubmit(toBody(values)))} noValidate>
      <div className="form-row">
        <FormTextField control={control} name="name" label="Platform / agency" autoFocus />
        <Controller
          control={control}
          name="type"
          render={({ field }) => (
            <Select label="Type" options={typeOptions} value={field.value as never} onChange={field.onChange} />
          )}
        />
      </div>
      <div className="form-row">
        <Controller
          control={control}
          name="status"
          render={({ field }) => (
            <Select label="Status" options={statusOptions} value={field.value as never} onChange={field.onChange} />
          )}
        />
        <FormTextField
          control={control}
          name="login"
          label="Login / email (no password)"
          autoComplete="off"
          description="The address or username you sign in with. Never store a password here."
        />
      </div>
      <FormTextField control={control} name="profile_url" label="Profile URL" type="url" placeholder="https://" />
      <div className="form-row">
        <Controller
          control={control}
          name="organization_id"
          render={({ field }) => (
            <OrganizationPicker
              label="Company"
              value={field.value}
              onChange={field.onChange}
              initialLabel={initial?.organization_name}
            />
          )}
        />
        <Controller
          control={control}
          name="contact_id"
          render={({ field }) => (
            <ContactPicker label="Contact person" value={field.value} onChange={field.onChange} initialLabel={initial?.contact_name} />
          )}
        />
      </div>

      <fieldset className="form-section">
        <legend>What it states</legend>
        <div className="form-row">
          <FormTextField control={control} name="day_rate" label="Day rate" inputMode="decimal" description="Optional." />
          <FormTextField control={control} name="currency" label="Currency" />
        </div>
        <FormTextField
          control={control}
          name="availability"
          label="Availability"
          placeholder="from 01/2027, part-time, remote/Vienna"
        />
      </fieldset>

      <fieldset className="form-section">
        <legend>Review</legend>
        <div className="form-row">
          <Controller
            control={control}
            name="recurrence_rule"
            render={({ field }) => (
              <Select
                label="Review"
                options={recurrenceOptions.map((o) => ({ value: o.value, label: o.label }))}
                value={field.value as never}
                onChange={field.onChange}
              />
            )}
          />
          <FormTextField control={control} name="recurrence_interval" label={`Every how many ${units}`} inputMode="numeric" />
        </div>
        <div className="form-row">
          <Controller
            control={control}
            name="last_reviewed_on"
            render={({ field, fieldState }) => (
              <DatePicker
                label="Last reviewed"
                value={field.value}
                onChange={field.onChange}
                description="Set automatically when the review task is done."
                errorMessage={fieldState.error?.message}
              />
            )}
          />
          <Controller
            control={control}
            name="last_contact_on"
            render={({ field, fieldState }) => (
              <DatePicker
                label="Last contact"
                value={field.value}
                onChange={field.onChange}
                description="Optional."
                errorMessage={fieldState.error?.message}
              />
            )}
          />
        </div>
      </fieldset>

      <FormTextField
        control={control}
        name="notes"
        label="Notes"
        rows={8}
        description="Character limits, listed skills, which CV version was sent."
      />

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
