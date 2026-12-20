import { zodResolver } from '@hookform/resolvers/zod'
import type { ReactNode } from 'react'
import { Controller, useForm } from 'react-hook-form'
import { z } from 'zod'
import type { LeadRead } from '../api/types'
import { categoryOptions, verdictOptions } from '../leads'
import { Button } from './ui/Button'
import { DatePicker } from './ui/DatePicker'
import { FormTextField } from './ui/FormTextField'
import { MarkdownField } from './ui/MarkdownField'
import { Select } from './ui/Select'

// What a lead candidate proposal carries (backend LeadCandidateCreate). It is
// not in the generated types, because a proposal's payload is a free-form
// object, so it is picked from the Read type. No status, contact or promotion
// field: an approved candidate always starts as "checked".
export type LeadBody = Pick<
  LeadRead,
  | 'company_name'
  | 'source'
  | 'collected_on'
  | 'address'
  | 'postal_code'
  | 'city'
  | 'industry'
  | 'firmenbuch_number'
  | 'domain'
  | 'source_url'
  | 'score'
  | 'verdict'
  | 'category'
  | 'entry_angle'
>

// Text in the form; the empty string is "nothing" and goes to the API as null.
const optional = z.string().trim()

const formSchema = z.object({
  company_name: z.string().trim().min(1, 'Company name is required.'),
  source: z.string().trim().min(1, 'Source is required.'),
  collected_on: z.string().min(1, 'Collected is required.'),
  address: optional,
  postal_code: optional,
  city: optional,
  industry: optional,
  firmenbuch_number: optional,
  domain: optional,
  source_url: optional.refine((v) => v === '' || /^https?:\/\//i.test(v), 'Start with http:// or https://.'),
  score: optional.refine((v) => v === '' || (/^\d+$/.test(v) && Number(v) <= 10), 'A whole number from 0 to 10.'),
  verdict: z.string(),
  category: z.string(),
  entry_angle: z.string(),
})

type FormInput = z.input<typeof formSchema>
type FormOutput = z.output<typeof formSchema>

const toBody = (v: FormOutput): LeadBody => ({
  company_name: v.company_name,
  source: v.source,
  collected_on: v.collected_on,
  address: v.address || null,
  postal_code: v.postal_code || null,
  city: v.city || null,
  industry: v.industry || null,
  firmenbuch_number: v.firmenbuch_number || null,
  domain: v.domain || null,
  source_url: v.source_url || null,
  score: v.score === '' ? null : Number(v.score),
  verdict: (v.verdict || null) as LeadBody['verdict'],
  category: (v.category || null) as LeadBody['category'],
  entry_angle: v.entry_angle.trim() || null,
})

const toDefaults = (lead?: Partial<LeadRead>): FormInput => ({
  company_name: lead?.company_name ?? '',
  source: lead?.source ?? '',
  collected_on: lead?.collected_on ?? '',
  address: lead?.address ?? '',
  postal_code: lead?.postal_code ?? '',
  city: lead?.city ?? '',
  industry: lead?.industry ?? '',
  firmenbuch_number: lead?.firmenbuch_number ?? '',
  domain: lead?.domain ?? '',
  source_url: lead?.source_url ?? '',
  score: lead?.score == null ? '' : String(lead.score),
  verdict: lead?.verdict ?? '',
  category: lead?.category ?? '',
  entry_angle: lead?.entry_angle ?? '',
})

// The lead form of the Approvals inbox: edit a proposed candidate before it is
// approved. Same props as OrganizationForm.
export function LeadForm({
  initial,
  onSubmit,
  submitLabel,
  pending,
  error,
  cancel,
}: {
  initial?: Partial<LeadRead>
  onSubmit: (body: LeadBody) => void
  submitLabel: string
  pending: boolean
  error: Error | null
  cancel: ReactNode
}) {
  const { control, handleSubmit } = useForm<FormInput, unknown, FormOutput>({
    resolver: zodResolver(formSchema),
    defaultValues: toDefaults(initial),
  })

  return (
    <form className="panel form" onSubmit={handleSubmit((values) => onSubmit(toBody(values)))} noValidate>
      <FormTextField control={control} name="company_name" label="Company name" autoFocus />

      <div className="form-row">
        <FormTextField control={control} name="source" label="Source" placeholder="Where the data was found" />
        <Controller
          control={control}
          name="collected_on"
          render={({ field, fieldState }) => (
            <DatePicker
              label="Collected"
              value={field.value}
              onChange={field.onChange}
              maxValue={today()}
              errorMessage={fieldState.error?.message}
            />
          )}
        />
      </div>
      <FormTextField control={control} name="source_url" label="Source URL" placeholder="https://" />

      <div className="form-row">
        <FormTextField control={control} name="city" label="City" />
        <FormTextField control={control} name="industry" label="Industry" />
      </div>
      <div className="form-row">
        <FormTextField control={control} name="address" label="Address" />
        <FormTextField control={control} name="postal_code" label="Postcode" />
      </div>
      <div className="form-row">
        <FormTextField control={control} name="domain" label="Domain" placeholder="acme.example" />
        <FormTextField control={control} name="firmenbuch_number" label="Firmenbuch number" placeholder="FN 123456 a" />
      </div>

      <div className="form-row">
        <FormTextField control={control} name="score" label="Score (0–10)" inputMode="numeric" />
        <Controller
          control={control}
          name="verdict"
          render={({ field }) => (
            <Select
              label="Verdict"
              emptyLabel="None"
              options={verdictOptions}
              value={field.value as LeadBody['verdict'] & string}
              onChange={field.onChange}
            />
          )}
        />
        <Controller
          control={control}
          name="category"
          render={({ field }) => (
            <Select
              label="Category"
              emptyLabel="None"
              options={categoryOptions}
              value={field.value as LeadBody['category'] & string}
              onChange={field.onChange}
            />
          )}
        />
      </div>

      <Controller
        control={control}
        name="entry_angle"
        render={({ field }) => (
          <MarkdownField
            label="Report"
            value={field.value ?? ''}
            onChange={field.onChange}
            onBlur={field.onBlur}
            inputRef={field.ref}
            rows={8}
          />
        )}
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

const today = () => {
  const d = new Date()
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}
