import { zodResolver } from '@hookform/resolvers/zod'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Link, useRouteContext } from '@tanstack/react-router'
import { type ReactNode, useEffect, useRef, useState } from 'react'
import { Button as AriaButton, Disclosure, DisclosurePanel, Heading } from 'react-aria-components'
import { flushSync } from 'react-dom'
import { type Control, Controller, type FieldErrors, useForm, useWatch } from 'react-hook-form'
import { z } from 'zod'
import type { ContactCreate, ContactRead } from '../api/types'
import { splitTags } from '../format'
import {
  firstContactBasisOptions,
  lifecycleOptions,
  NO_CHANNEL_BASIS,
  relationOptions,
  sourceOptions,
  useDuplicateContacts,
} from '../contacts'
import { DEFAULT_INTERVAL_DAYS, intervalOptions } from '../keepInTouch'
import { createOrganization } from '../organizations'
import { DuplicateWarning } from './DuplicateWarning'
import { OrganizationPicker } from './RecordPickers'
import { Button } from './ui/Button'
import { Checkbox } from './ui/Checkbox'
import { DatePicker } from './ui/DatePicker'
import { FormTagPicker } from './TagPicker'
import { FormTextField } from './ui/FormTextField'
import { Modal } from './ui/Modal'
import { Select } from './ui/Select'
import { TextField } from './ui/TextField'

// Every text field is a string in the form; the empty string is how an input
// says "nothing", and it goes to the API as null. On an edit that is also how a
// field gets cleared.
const optional = z.string().trim()

const pattern = (re: RegExp, message: string) => optional.refine((v) => v === '' || re.test(v), message)
const email = optional.refine((v) => v === '' || z.email().safeParse(v).success, 'Enter a valid email address.')

// The backend's rules (schemas/contact.py, schemas/common.py), checked here so
// a typo is caught on the field instead of coming back as a 422.
const formSchema = z
  .object({
    name: z.string().trim().min(1, 'Name is required.'),
    job_title: optional,
    organization_id: z.string().nullable(),
    email,
    email_secondary: email,
    phone: optional,
    phone_secondary: optional,
    website: optional,
    street: optional,
    postal_code: optional,
    city: optional,
    country: pattern(/^[A-Za-z]{2}$/, 'Two letters, like AT or DE.'),
    lifecycle_status: z.enum(['', ...lifecycleOptions.map((o) => o.value)]),
    relation_type: z.enum(['', ...relationOptions.map((o) => o.value)]),
    source: z.enum(['', ...sourceOptions.map((o) => o.value)]),
    works_with_freelancers: z.enum(['', 'yes', 'no']),
    known_day_rate: pattern(/^\d{1,12}([.,]\d{1,2})?$/, 'An amount like 850 or 850.50.'),
    rate_currency: optional,
    preferred_language: pattern(/^[A-Za-z]{2}$/, 'Two letters, like de or en.'),
    birthday: z.string(),
    first_contact_basis: z.enum(firstContactBasisOptions.map((o) => o.value)),
    consent_since: z.string(),
    consent_source: optional,
    do_not_contact: z.boolean(),
  retention_keep: z.boolean(),
    // '' is off; otherwise a number of days, from the select.
    keep_in_touch_days: z.string(),
    tags: optional,
    notes: optional,
  })
  // The router refuses a rate without its currency, as it refuses a deal's
  // volume without a unit. The currency is only checked when there is a rate.
  .refine((v) => v.known_day_rate === '' || /^[A-Za-z]{3}$/.test(v.rate_currency), {
    path: ['rate_currency'],
    message: 'Three letters, like EUR.',
  })

type FormInput = z.input<typeof formSchema>
type FormOutput = z.output<typeof formSchema>

const orNull = (v: string) => v || null

const toBody = (v: FormOutput): ContactCreate => ({
  name: v.name,
  job_title: orNull(v.job_title),
  organization_id: v.organization_id,
  email: orNull(v.email),
  email_secondary: orNull(v.email_secondary),
  phone: orNull(v.phone),
  phone_secondary: orNull(v.phone_secondary),
  website: orNull(v.website),
  street: orNull(v.street),
  postal_code: orNull(v.postal_code),
  city: orNull(v.city),
  country: v.country ? v.country.toUpperCase() : null,
  lifecycle_status: v.lifecycle_status || null,
  relation_type: v.relation_type || null,
  source: v.source || null,
  works_with_freelancers: v.works_with_freelancers === '' ? null : v.works_with_freelancers === 'yes',
  // Sent as a string, like every amount in the API: a double cannot hold 0.10.
  // A comma is what a German keyboard types for the decimal point.
  known_day_rate: v.known_day_rate ? v.known_day_rate.replace(',', '.') : null,
  rate_currency: v.known_day_rate ? v.rate_currency.toUpperCase() : null,
  preferred_language: v.preferred_language ? v.preferred_language.toLowerCase() : null,
  birthday: v.birthday || null,
  first_contact_basis: v.first_contact_basis,
  consent_since: v.consent_since || null,
  consent_source: v.consent_source || null,
  do_not_contact: v.do_not_contact,
  retention_keep: v.retention_keep,
  keep_in_touch_days: v.keep_in_touch_days ? Number(v.keep_in_touch_days) : null,
  tags: splitTags(v.tags),
  notes: orNull(v.notes),
})

const toDefaults = (c?: ContactRead, organizationId?: string): FormInput => ({
  name: c?.name ?? '',
  job_title: c?.job_title ?? '',
  organization_id: c ? (c.organization_id ?? null) : (organizationId ?? null),
  email: c?.email ?? '',
  email_secondary: c?.email_secondary ?? '',
  phone: c?.phone ?? '',
  phone_secondary: c?.phone_secondary ?? '',
  website: c?.website ?? '',
  street: c?.street ?? '',
  postal_code: c?.postal_code ?? '',
  city: c?.city ?? '',
  country: c?.country ?? '',
  lifecycle_status: c?.lifecycle_status ?? '',
  relation_type: c?.relation_type ?? '',
  source: c?.source ?? '',
  works_with_freelancers: c?.works_with_freelancers == null ? '' : c.works_with_freelancers ? 'yes' : 'no',
  known_day_rate: c?.known_day_rate ?? '',
  rate_currency: c?.rate_currency ?? 'EUR',
  preferred_language: c?.preferred_language ?? '',
  birthday: c?.birthday ?? '',
  first_contact_basis: c?.first_contact_basis ?? 'postal_or_in_person_only',
  consent_since: c?.consent_since ?? '',
  consent_source: c?.consent_source ?? '',
  do_not_contact: c?.do_not_contact ?? false,
  retention_keep: c?.retention_keep ?? false,
  keep_in_touch_days: c?.keep_in_touch_days == null ? '' : String(c.keep_in_touch_days),
  tags: c?.tags.join(', ') ?? '',
  notes: c?.notes ?? '',
})

const freelancerOptions: { value: 'yes' | 'no'; label: string }[] = [
  { value: 'yes', label: 'Works with freelancers' },
  { value: 'no', label: 'Does not use freelancers' },
]

// The fields under "More fields". An invalid one opens the section on submit.
const moreFields = [
  'email_secondary',
  'phone_secondary',
  'website',
  'street',
  'postal_code',
  'city',
  'country',
  'source',
  'works_with_freelancers',
  'known_day_rate',
  'rate_currency',
  'preferred_language',
  'birthday',
  'retention_keep',
] as const satisfies readonly (keyof FormInput)[]

export function ContactForm({
  initial,
  organization,
  onSubmit,
  submitLabel,
  pending,
  error,
  cancel,
  startAtBasis,
}: {
  // Absent for a new contact.
  initial?: ContactRead
  // Preselected on a new contact opened from an organization's page.
  organization?: { id: string; name: string }
  onSubmit: (body: ContactCreate) => void
  submitLabel: string
  pending: boolean
  error: Error | null
  cancel: ReactNode
  // Opens on the first-contact basis instead of the name: where a blocked
  // address's "Set the contact basis" link lands.
  startAtBasis?: boolean
}) {
  const { control, handleSubmit, setValue, getValues } = useForm<FormInput, unknown, FormOutput>({
    resolver: zodResolver(formSchema),
    defaultValues: toDefaults(initial, organization?.id),
  })
  // A new organization made from here is chosen at once; the picker is keyed
  // on it so it restarts showing the new name.
  const [created, setCreated] = useState<{ id: string; name: string } | null>(null)
  // A contact that becomes a customer or a partner is kept in touch with every
  // 90 days, unless the interval was already set or touched here. The server
  // applies the same default, but this form always sends the field, so it
  // would never get the chance (#551).
  // Chosen by hand, even if the choice was Off: then it is not filled in again.
  const intervalTouched = useRef(false)
  // Like the server: a contact that already was one does not become one again.
  const wasClose =
    initial?.relation_type === 'customer' || initial?.relation_type === 'partner' || initial?.lifecycle_status === 'customer'
  const suggestInterval = (becomesClose: boolean) => {
    if (!becomesClose || wasClose || getValues('keep_in_touch_days') !== '') return
    if (intervalTouched.current) return
    setValue('keep_in_touch_days', String(DEFAULT_INTERVAL_DAYS), { shouldDirty: false })
  }
  const orgLabel = created?.name ?? initial?.organization_name ?? organization?.name ?? null
  // Closed only for a new contact: on an edit, hidden values would look lost.
  const [moreOpen, setMoreOpen] = useState(Boolean(initial))
  // flushSync: react-hook-form focuses the first invalid field as soon as this
  // returns, and a field in a closed panel cannot take focus.
  const openOnInvalid = (errors: FieldErrors<FormInput>) => {
    if (moreFields.some((name) => errors[name])) flushSync(() => setMoreOpen(true))
  }

  return (
    <form className="panel form" onSubmit={handleSubmit((values) => onSubmit(toBody(values)), openOnInvalid)} noValidate>
      <FormTextField control={control} name="name" label="Name" autoFocus={!startAtBasis} />
      <div className="form-row">
        <FormTextField control={control} name="job_title" label="Job title" />
        <div className="field-with-action">
          <Controller
            control={control}
            name="organization_id"
            render={({ field }) => (
              <OrganizationPicker
                key={created?.id}
                value={field.value}
                onChange={field.onChange}
                initialLabel={orgLabel}
              />
            )}
          />
          <NewOrganization
            onCreated={(org) => {
              setCreated(org)
              setValue('organization_id', org.id, { shouldDirty: true })
            }}
          />
        </div>
      </div>

      <fieldset className="form-section">
        <legend>Reach</legend>
        <FormTextField control={control} name="email" label="Email" type="email" />
        <FirstContactBasis control={control} initial={initial} startAtBasis={startAtBasis} />
        <FormTextField control={control} name="phone" label="Phone" type="tel" />
        <Controller
          control={control}
          name="do_not_contact"
          render={({ field }) => (
            <Checkbox
              isSelected={field.value}
              onChange={field.onChange}
              description="Overrides the basis: no email link at all."
            >
              Do not contact
            </Checkbox>
          )}
        />
      </fieldset>
      {/* Only on create: an edit is the contact itself, already known. */}
      {!initial && <Duplicates control={control} />}

      <fieldset className="form-section">
        <legend>Relationship</legend>
        <div className="form-row">
          <Controller
            control={control}
            name="lifecycle_status"
            render={({ field }) => (
              <Select
                label="Status"
                emptyLabel="Not set"
                options={lifecycleOptions}
                value={field.value}
                onChange={(v) => {
                  field.onChange(v)
                  suggestInterval(v === 'customer')
                }}
              />
            )}
          />
          <Controller
            control={control}
            name="relation_type"
            render={({ field }) => (
              <Select
                label="Type"
                emptyLabel="Not set"
                options={relationOptions}
                value={field.value}
                onChange={(v) => {
                  field.onChange(v)
                  suggestInterval(v === 'customer' || v === 'partner')
                }}
              />
            )}
          />
        </div>
        <div className="form-row">
          <Controller
            control={control}
            name="keep_in_touch_days"
            render={({ field }) => (
              <Select
                label="Keep in touch"
                options={intervalOptions(initial?.keep_in_touch_days)}
                value={field.value}
                onChange={(v) => {
                  intervalTouched.current = true
                  field.onChange(v)
                }}
              />
            )}
          />
        </div>
      </fieldset>

      <fieldset className="form-section">
        <legend>Filing</legend>
        <FormTagPicker control={control} name="tags" label="Tags" description="Separated by commas." />
        <FormTextField control={control} name="notes" label="Notes" rows={10} />
      </fieldset>

      <Disclosure className="more-fields" isExpanded={moreOpen} onExpandedChange={setMoreOpen}>
        <Heading level={2}>
          <AriaButton slot="trigger" className="more-fields-trigger">
            <svg className="more-fields-chevron" aria-hidden="true" viewBox="0 0 16 16">
              <path d="M6 4l4 4-4 4" fill="none" stroke="currentColor" strokeWidth={2} />
            </svg>
            More fields
          </AriaButton>
        </Heading>
        <DisclosurePanel>
          {/* The layout is on this wrapper: a `display` on the panel would
              override the `hidden` attribute that closes it. */}
          <div className="more-fields-body">
            <div className="form-row">
              <FormTextField control={control} name="email_secondary" label="Second email" type="email" />
              <FormTextField control={control} name="phone_secondary" label="Second phone" type="tel" />
            </div>
            <FormTextField control={control} name="website" label="Website" placeholder="https://" />
            <fieldset className="form-section">
              <legend>Address</legend>
              <FormTextField control={control} name="street" label="Street" />
              <div className="form-row form-row-3">
                <FormTextField control={control} name="postal_code" label="Postcode" />
                <FormTextField control={control} name="city" label="City" />
                <FormTextField control={control} name="country" label="Country" placeholder="AT" maxLength={2} />
              </div>
            </fieldset>
            <div className="form-row">
              <Controller
                control={control}
                name="source"
                render={({ field }) => (
                  <Select
                    label="Source"
                    emptyLabel="Not set"
                    options={sourceOptions}
                    value={field.value}
                    onChange={field.onChange}
                  />
                )}
              />
              <Controller
                control={control}
                name="works_with_freelancers"
                render={({ field }) => (
                  <Select
                    label="Works with freelancers?"
                    emptyLabel="Never asked"
                    options={freelancerOptions}
                    value={field.value}
                    onChange={field.onChange}
                  />
                )}
              />
            </div>
            <div className="form-row">
              <FormTextField control={control} name="known_day_rate" label="Known day rate" inputMode="decimal" />
              <FormTextField control={control} name="rate_currency" label="Currency" maxLength={3} />
            </div>
            <div className="form-row">
              <FormTextField
                control={control}
                name="preferred_language"
                label="Preferred language"
                placeholder="de"
                maxLength={2}
              />
              <Controller
                control={control}
                name="birthday"
                render={({ field }) => (
                  <DatePicker
                    label="Birthday"
                    value={field.value}
                    onChange={field.onChange}
                    minValue="1900-01-01"
                    maxValue={today()}
                  />
                )}
              />
            </div>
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
          </div>
        </DisclosurePanel>
      </Disclosure>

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

// A company that is not on file yet, made without leaving the contact form:
// its name is enough, the rest can be filled in on its own page later.
function NewOrganization({ onCreated }: { onCreated: (org: { id: string; name: string }) => void }) {
  const { api } = useRouteContext({ from: '/_authed' })
  const queryClient = useQueryClient()
  const [open, setOpen] = useState(false)
  const [name, setName] = useState('')
  const mutation = useMutation({
    mutationFn: () => createOrganization(api, { name: name.trim(), ...NO_CHANNEL_BASIS }),
    onSuccess: async (org) => {
      await queryClient.invalidateQueries({ queryKey: ['organizations'] })
      onCreated({ id: org.id, name: org.name })
      setOpen(false)
      setName('')
    },
  })

  return (
    <>
      <Button variant="quiet" className="link-button" onPress={() => setOpen(true)}>
        New organization
      </Button>
      <Modal title="New organization" isOpen={open} onOpenChange={setOpen}>
        {/* Its own form, not nested in the contact form: Enter here saves the
            organization, not the contact. */}
        <form
          className="quick-form"
          onSubmit={(e) => {
            e.preventDefault()
            e.stopPropagation()
            if (name.trim()) mutation.mutate()
          }}
        >
          <TextField label="Name" value={name} onChange={setName} autoFocus />
          {mutation.error && (
            <p className="form-error" role="alert">
              {mutation.error.message}
            </p>
          )}
          <div className="form-actions">
            <Button variant="quiet" onPress={() => setOpen(false)}>
              Cancel
            </Button>
            <Button type="submit" isDisabled={!name.trim() || mutation.isPending}>
              {mutation.isPending ? 'Creating…' : 'Create'}
            </Button>
          </div>
        </form>
      </Modal>
    </>
  )
}

// May an unsolicited email go out? Asked right below the address, once there
// is one. Hiding a field here keeps its value.
function FirstContactBasis({
  control,
  initial,
  startAtBasis,
}: {
  control: Control<FormInput, unknown, FormOutput>
  initial?: ContactRead
  startAtBasis?: boolean
}) {
  const [email, emailSecondary, basis, since, source] = useWatch({
    control,
    name: ['email', 'email_secondary', 'first_contact_basis', 'consent_since', 'consent_source'],
  })
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (startAtBasis) ref.current?.scrollIntoView?.({ block: 'start' })
  }, [startAtBasis])

  // What is on record stays on screen while it is being changed or cleared.
  const recordedConsent = Boolean(initial?.consent_since || initial?.consent_source)
  // A proposed new contact comes without the fields the agent left out.
  const recordedBasis = (initial?.first_contact_basis ?? 'postal_or_in_person_only') !== 'postal_or_in_person_only'
  // Once typed into, the consent row stays: emptying a field to retype it must
  // not take the field away.
  const [consentTyped, setConsentTyped] = useState(false)
  if (!consentTyped && (since || source)) setConsentTyped(true)
  const showConsent = recordedConsent || basis === 'consent_given' || consentTyped || Boolean(since || source)
  const shown =
    Boolean(email.trim() || emailSecondary.trim()) ||
    basis !== 'postal_or_in_person_only' ||
    recordedBasis ||
    showConsent ||
    startAtBasis
  if (!shown) return null

  return (
    <div id="first-contact" className="first-contact" ref={ref}>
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
      <p className="row-meta">
        May an unsolicited email go out at all (§174 TKG)? Without a recorded basis, every email link stays
        disabled. This records your judgement; nothing is looked up.
      </p>
      {showConsent && (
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
      )}
    </div>
  )
}

// The contacts the one being typed may already be, as links to open instead.
// Saving goes on regardless: two people can share a name (#141).
function Duplicates({ control }: { control: Control<FormInput, unknown, FormOutput> }) {
  const { api } = useRouteContext({ from: '/_authed' })
  const [name, email, emailSecondary] = useWatch({
    control,
    name: ['name', 'email', 'email_secondary'],
  })
  // An address typed only into the second field is checked too.
  const matches = useDuplicateContacts(api, name, email.trim() ? email : emailSecondary)
  return (
    <DuplicateWarning
      matches={matches}
      action={(contact) => (
        <Link to="/contacts/$contactId" params={{ contactId: contact.id }} className="button button-quiet">
          Open
        </Link>
      )}
    />
  )
}
