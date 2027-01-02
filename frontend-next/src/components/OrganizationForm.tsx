import { zodResolver } from '@hookform/resolvers/zod'
import { type ReactNode, useEffect, useRef } from 'react'
import { Controller, useForm } from 'react-hook-form'
import { z } from 'zod'
import type { OrganizationCreate, OrganizationRead } from '../api/types'
import { firstContactBasisOptions } from '../contacts'
import { Button } from './ui/Button'
import { Checkbox } from './ui/Checkbox'
import { DatePicker } from './ui/DatePicker'
import { FormTextField } from './ui/FormTextField'
import { Select } from './ui/Select'

// Every field is text in the form; the empty string is how an input says
// "nothing", and it goes to the API as null — the same as the Flutter form.
// On an edit that is also how a field gets cleared.
const optional = z.string().trim()

const formSchema = z.object({
  name: z.string().trim().min(1, 'Name is required.'),
  // Stored as a bare domain. A pasted URL is the common case, so the scheme and
  // anything after the host are dropped rather than rejected.
  domain: optional.transform((v) => v.replace(/^https?:\/\//i, '').replace(/\/.*$/, '')),
  industry: optional,
  email: optional.refine((v) => v === '' || z.email().safeParse(v).success, 'Enter a valid email address.'),
  phone: optional,
  address: optional,
  notes: optional,
  first_contact_basis: z.enum(firstContactBasisOptions.map((o) => o.value)),
  consent_since: z.string(),
  consent_source: optional,
  do_not_contact: z.boolean(),
  retention_keep: z.boolean(),
})

type FormInput = z.input<typeof formSchema>
type FormOutput = z.output<typeof formSchema>

const toBody = (values: FormOutput): OrganizationCreate => ({
  name: values.name,
  domain: values.domain || null,
  industry: values.industry || null,
  email: values.email || null,
  phone: values.phone || null,
  address: values.address || null,
  notes: values.notes || null,
  first_contact_basis: values.first_contact_basis,
  consent_since: values.consent_since || null,
  consent_source: values.consent_source || null,
  do_not_contact: values.do_not_contact,
  retention_keep: values.retention_keep,
})

const toDefaults = (org?: OrganizationRead): FormInput => ({
  name: org?.name ?? '',
  domain: org?.domain ?? '',
  industry: org?.industry ?? '',
  email: org?.email ?? '',
  phone: org?.phone ?? '',
  address: org?.address ?? '',
  notes: org?.notes ?? '',
  first_contact_basis: org?.first_contact_basis ?? 'postal_or_in_person_only',
  consent_since: org?.consent_since ?? '',
  consent_source: org?.consent_source ?? '',
  do_not_contact: org?.do_not_contact ?? false,
  retention_keep: org?.retention_keep ?? false,
})

export function OrganizationForm({
  initial,
  onSubmit,
  submitLabel,
  pending,
  error,
  cancel,
  startAtBasis,
}: {
  // Absent for a new organization.
  initial?: OrganizationRead
  onSubmit: (body: OrganizationCreate) => void
  submitLabel: string
  pending: boolean
  error: Error | null
  // A link rendered with the button's look; where Cancel goes is the caller's.
  cancel: ReactNode
  // Opens on the first-contact basis instead of the name: where a blocked
  // address's "Set the contact basis" link lands.
  startAtBasis?: boolean
}) {
  const { control, handleSubmit } = useForm<FormInput, unknown, FormOutput>({
    resolver: zodResolver(formSchema),
    defaultValues: toDefaults(initial),
  })
  const basisRef = useRef<HTMLFieldSetElement>(null)
  useEffect(() => {
    if (startAtBasis) basisRef.current?.scrollIntoView?.({ block: 'start' })
  }, [startAtBasis])

  return (
    <form className="panel form" onSubmit={handleSubmit((values) => onSubmit(toBody(values)))} noValidate>
      <FormTextField control={control} name="name" label="Name" autoFocus={!startAtBasis} />

      <div className="form-row">
        <FormTextField control={control} name="domain" label="Domain" placeholder="acme.example" />
        <FormTextField control={control} name="industry" label="Industry" />
      </div>

      <div className="form-row">
        <FormTextField
          control={control}
          name="email"
          label="Email"
          type="email"
          placeholder="office@acme.example"
        />
        <FormTextField control={control} name="phone" label="Phone" type="tel" />
      </div>

      <FormTextField control={control} name="address" label="Address" rows={2} />

      <fieldset id="first-contact" className="form-section" ref={basisRef}>
        <legend>First contact</legend>
        <p className="row-meta">
          May an unsolicited email go out at all (§174 TKG)? Without a recorded basis, its email link stays
          disabled. This records your judgement; nothing is looked up.
        </p>
        <Controller
          control={control}
          name="first_contact_basis"
          render={({ field }) => (
            <Select
              label="Basis"
              options={firstContactBasisOptions}
              value={field.value}
              onChange={(v) => field.onChange(v || 'postal_or_in_person_only')}
              autoFocus={startAtBasis}
            />
          )}
        />
        <div className="form-row">
          <Controller
            control={control}
            name="consent_since"
            render={({ field }) => (
              <DatePicker label="Consent since" value={field.value} onChange={field.onChange} maxValue={today()} />
            )}
          />
          <FormTextField
            control={control}
            name="consent_source"
            label="Consent source"
            placeholder="Where it came from"
          />
        </div>
        <Controller
          control={control}
          name="do_not_contact"
          render={({ field }) => (
            <Checkbox
              isSelected={field.value}
              onChange={field.onChange}
              description="Overrides the basis: no email link."
            >
              Do not contact
            </Checkbox>
          )}
        />
      </fieldset>
      <Controller
        control={control}
        name="retention_keep"
        render={({ field }) => (
          <Checkbox
            isSelected={field.value}
            onChange={field.onChange}
            description="Never list this for deletion. Outreach data is otherwise listed 2 years after the last contact."
          >
            Keep
          </Checkbox>
        )}
      />
      <FormTextField control={control} name="notes" label="Notes" rows={10} />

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
