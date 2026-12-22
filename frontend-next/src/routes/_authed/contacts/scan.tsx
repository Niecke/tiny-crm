import { zodResolver } from '@hookform/resolvers/zod'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { createFileRoute, Link, useNavigate } from '@tanstack/react-router'
import { useEffect, useRef, useState } from 'react'
import { FileTrigger } from 'react-aria-components'
import { Controller, useForm, useWatch } from 'react-hook-form'
import { z } from 'zod'
import type { BusinessCardImport, BusinessCardScan } from '../../../api/types'
import { cardScanQuery, cardScansQuery, importCard, scanCard } from '../../../businessCards'
import { contactQuery, invalidateContacts, NO_CHANNEL_BASIS } from '../../../contacts'
import { CardScanList } from '../../../components/CardScanList'
import { OrganizationPicker } from '../../../components/RecordPickers'
import { Button } from '../../../components/ui/Button'
import { FormTextField } from '../../../components/ui/FormTextField'
import { Segmented } from '../../../components/ui/Segmented'

// Business card scanning (#262): photograph the card, check what was read,
// file it as a contact and — if it is new — the company. The worker reads the
// card (#287), so the next one can be photographed at once.

// The scan being reviewed is part of the URL: the phone's back button returns
// to the list, and a reload keeps the review.
const searchSchema = z.object({
  scan: z.string().optional().catch(undefined),
})

export const Route = createFileRoute('/_authed/contacts/scan')({
  validateSearch: searchSchema,
  component: ScanCard,
})

function ScanCard() {
  const { api } = Route.useRouteContext()
  const { scan: openId, ...filters } = Route.useSearch()
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const [front, setFront, releaseFront] = usePhoto()
  const [back, setBack, releaseBack] = usePhoto()
  const uploads = useUploads()

  const upload = useMutation({
    mutationFn: ({ front, back }: Upload) => scanCard(api, front.file, back?.file ?? null),
    onSuccess: async (scan, sent) => {
      uploads.keep(scan.id, sent)
      releaseFront()
      releaseBack()
      await queryClient.invalidateQueries({ queryKey: cardScansQuery(api).queryKey })
    },
  })

  const open = (scan: string | undefined, replace = false) =>
    navigate({ to: '/contacts/scan', search: { ...filters, scan }, replace })

  return (
    <div className="page page-narrow">
      <Link to="/contacts" search={filters} className="back-link">
        ← Contacts
      </Link>
      <header className="page-header">
        <h1>Scan business card</h1>
      </header>
      {openId ? (
        <OpenScan
          key={openId}
          id={openId}
          photos={uploads.get(openId)}
          onImported={() => uploads.drop(openId)}
          onClose={() => open(undefined, true)}
        />
      ) : (
        <>
          <CardPhotos
            front={front}
            back={back}
            onFront={setFront}
            onBack={setBack}
            onRead={() => front && upload.mutate({ front, back })}
            pending={upload.isPending}
            error={upload.error}
          />
          <CardScanList
            api={api}
            photos={(id) => {
              const held = uploads.get(id)
              return held ? { front: held.front.file, back: held.back?.file ?? null } : null
            }}
            onReview={(id) => open(id)}
            onDiscarded={uploads.drop}
            onRetried={uploads.move}
          />
        </>
      )}
    </div>
  )
}

// --- Step 1: the photos ------------------------------------------------------

function CardPhotos({
  front,
  back,
  onFront,
  onBack,
  onRead,
  pending,
  error,
}: {
  front: Photo | null
  back: Photo | null
  onFront: (file: File | null) => void
  onBack: (file: File | null) => void
  onRead: () => void
  pending: boolean
  error: Error | null
}) {
  return (
    <form
      className="panel form"
      onSubmit={(e) => {
        e.preventDefault()
        onRead()
      }}
    >
      <p className="muted">
        Take a photo of each side, or upload photos you already have. The photos are sent to be read and deleted
        afterwards; no contact is saved until you have checked the draft.
      </p>
      <div className="card-sides">
        <CardSide label="Front" photo={front} onChange={onFront} isDisabled={pending} />
        <CardSide label="Back (optional)" photo={back} onChange={onBack} isDisabled={pending} />
      </div>
      {error && (
        <p className="form-error" role="alert">
          {error.message}
        </p>
      )}
      <div className="form-actions">
        <Button type="submit" isDisabled={!front || pending}>
          {pending ? 'Uploading…' : 'Read card'}
        </Button>
      </div>
    </form>
  )
}

// A chosen photo and the object URL its preview shows.
type Photo = { file: File; url: string }

// One side's photo. Its object URL holds the whole original file in memory,
// so it is released when the photo is replaced or removed, and when the page
// is left with one still chosen. `release` empties the slot without revoking,
// for a photo that has been handed to useUploads.
function usePhoto() {
  const [photo, setPhoto] = useState<Photo | null>(null)
  const current = useRef<Photo | null>(null)
  useEffect(() => {
    current.current = photo
  }, [photo])
  useEffect(
    () => () => {
      if (current.current) URL.revokeObjectURL(current.current.url)
    },
    [],
  )
  const change = (file: File | null) => {
    if (photo) URL.revokeObjectURL(photo.url)
    setPhoto(file ? { file, url: URL.createObjectURL(file) } : null)
  }
  const release = () => {
    current.current = null
    setPhoto(null)
  }
  return [photo, change, release] as const
}

// The photos of one upload.
type Upload = { front: Photo; back: Photo | null }

const revoke = ({ front, back }: Upload) => {
  URL.revokeObjectURL(front.url)
  if (back) URL.revokeObjectURL(back.url)
}

// Photos already uploaded, by scan id, for the review and for "Try again". Only
// in this tab's memory, and released when the scan is closed or the page left.
function useUploads() {
  const [uploads, setUploads] = useState<ReadonlyMap<string, Upload>>(() => new Map())
  const current = useRef(uploads)
  useEffect(() => {
    current.current = uploads
  }, [uploads])
  useEffect(() => () => current.current.forEach(revoke), [])

  const change = (edit: (next: Map<string, Upload>) => void) =>
    setUploads((previous) => {
      const next = new Map(previous)
      edit(next)
      return next
    })
  return {
    get: (id: string) => uploads.get(id),
    keep: (id: string, upload: Upload) => change((next) => next.set(id, upload)),
    move: (from: string, to: string) =>
      change((next) => {
        const upload = next.get(from)
        if (!upload) return
        next.delete(from)
        next.set(to, upload)
      }),
    drop: (id: string) =>
      change((next) => {
        const upload = next.get(id)
        if (!upload) return
        revoke(upload)
        next.delete(id)
      }),
  }
}

function CardSide({
  label,
  photo,
  onChange,
  isDisabled,
}: {
  label: string
  photo: Photo | null
  onChange: (file: File | null) => void
  isDisabled: boolean
}) {
  const pick = (list: FileList | null) => {
    const f = list?.[0]
    if (f) onChange(f)
  }
  return (
    <div className="field card-side">
      <span className="field-label">{label}</span>
      <div className="card-side-preview">
        {photo ? <img src={photo.url} alt={`${label} of the card`} /> : <span className="muted">No photo yet</span>}
      </div>
      <div className="card-side-actions">
        {/* On a phone this opens the camera; on a desktop it is a file picker. */}
        <FileTrigger acceptedFileTypes={['image/*']} defaultCamera="environment" onSelect={pick}>
          <Button variant="quiet" isDisabled={isDisabled}>
            Take photo
          </Button>
        </FileTrigger>
        <FileTrigger acceptedFileTypes={['image/*']} onSelect={pick}>
          <Button variant="quiet" isDisabled={isDisabled}>
            Upload
          </Button>
        </FileTrigger>
        {photo && (
          <Button variant="quiet" onPress={() => onChange(null)} isDisabled={isDisabled}>
            Remove
          </Button>
        )}
      </div>
    </div>
  )
}

// --- Step 2: check what was read --------------------------------------------

function OpenScan({
  id,
  photos,
  onImported,
  onClose,
}: {
  id: string
  photos: Upload | undefined
  onImported: () => void
  onClose: () => void
}) {
  const { api } = Route.useRouteContext()
  // Only an answer fetched now: a cached one could hold an outdated company match.
  const { data, error, isFetchedAfterMount } = useQuery(cardScanQuery(api, id))

  if (isFetchedAfterMount && data?.scan)
    return (
      <CardReview
        scanId={id}
        scan={data.scan}
        photos={[photos?.front ?? null, photos?.back ?? null]}
        onImported={onImported}
        onClose={onClose}
      />
    )

  return (
    <div className="panel form">
      {error ? (
        <p className="form-error" role="alert">
          {error.message}
        </p>
      ) : (
        <p className="muted" role="status">
          {data && data.status !== 'ready' ? 'This scan has no draft to review.' : 'Loading the draft…'}
        </p>
      )}
      <div className="form-actions">
        <Button variant="quiet" onPress={onClose}>
          Back to the list
        </Button>
      </div>
    </div>
  )
}

type CompanyChoice = 'existing' | 'new' | 'none'

const optional = z.string().trim()
const email = optional.refine((v) => v === '' || z.email().safeParse(v).success, 'Enter a valid email address.')

const formSchema = z
  .object({
    name: z.string().trim().min(1, 'Name is required.'),
    job_title: optional,
    email,
    email_secondary: email,
    phone: optional,
    phone_secondary: optional,
    website: optional,
    street: optional,
    postal_code: optional,
    city: optional,
    country: optional.refine((v) => v === '' || /^[A-Za-z]{2}$/.test(v), 'Two letters, like AT or DE.'),
    notes: optional,
    company: z.enum(['existing', 'new', 'none']),
    organization_id: z.string().nullable(),
    org_name: optional,
    org_domain: optional,
    // Checked below, and only for a new company: hidden behind "On file" or
    // "No company" it is not sent, and must not block the save.
    org_email: optional,
    org_phone: optional,
    org_address: optional,
  })
  .refine((v) => v.company !== 'existing' || v.organization_id, {
    path: ['organization_id'],
    message: 'Choose the company.',
  })
  .refine((v) => v.company !== 'new' || v.org_name, { path: ['org_name'], message: 'Name is required.' })
  .refine((v) => v.company !== 'new' || v.org_email === '' || z.email().safeParse(v.org_email).success, {
    path: ['org_email'],
    message: 'Enter a valid email address.',
  })

type FormInput = z.input<typeof formSchema>
type FormOutput = z.output<typeof formSchema>

const orNull = (v: string) => v || null

const toDefaults = (scan: BusinessCardScan): FormInput => {
  const c = scan.contact
  const o = scan.organization
  return {
    name: c.name ?? '',
    job_title: c.job_title ?? '',
    email: c.email ?? '',
    email_secondary: c.email_secondary ?? '',
    phone: c.phone ?? '',
    phone_secondary: c.phone_secondary ?? '',
    website: c.website ?? '',
    street: c.street ?? '',
    postal_code: c.postal_code ?? '',
    city: c.city ?? '',
    country: c.country ?? '',
    notes: c.notes ?? '',
    // A company already on file wins over making a second one.
    company: scan.match ? 'existing' : o ? 'new' : 'none',
    organization_id: scan.match?.id ?? null,
    // With no company read, "New company" starts from what the card does
    // show: the website's domain and the address printed on it.
    org_name: o?.name ?? '',
    org_domain: o ? (o.domain ?? '') : hostOf(c.website),
    org_email: o?.email ?? '',
    org_phone: o?.phone ?? '',
    org_address: o ? (o.address ?? '') : addressOf(c),
  }
}

// `https://www.acme.example/team` → `acme.example`; '' for anything else.
const hostOf = (website: string | null | undefined) => {
  if (!website) return ''
  try {
    return new URL(website.includes('://') ? website : `https://${website}`).hostname.replace(/^www\./, '')
  } catch {
    return ''
  }
}

const addressOf = (c: BusinessCardScan['contact']) =>
  [c.street, [c.postal_code, c.city].filter(Boolean).join(' '), c.country].filter(Boolean).join(', ')

const toBody = (v: FormOutput): BusinessCardImport => ({
  contact: {
    name: v.name,
    job_title: orNull(v.job_title),
    organization_id: v.company === 'existing' ? v.organization_id : null,
    email: orNull(v.email),
    email_secondary: orNull(v.email_secondary),
    phone: orNull(v.phone),
    phone_secondary: orNull(v.phone_secondary),
    website: orNull(v.website),
    street: orNull(v.street),
    postal_code: orNull(v.postal_code),
    city: orNull(v.city),
    country: v.country ? v.country.toUpperCase() : null,
    notes: orNull(v.notes),
    tags: [],
    ...NO_CHANNEL_BASIS,
  },
  organization:
    v.company === 'new'
      ? {
          name: v.org_name,
          domain: orNull(v.org_domain),
          email: orNull(v.org_email),
          phone: orNull(v.org_phone),
          address: orNull(v.org_address),
          ...NO_CHANNEL_BASIS,
        }
      : null,
})

const tokens = (n: number) => n.toLocaleString()

function CardReview({
  scanId,
  scan,
  photos,
  onImported,
  onClose,
}: {
  scanId: string
  scan: BusinessCardScan
  photos: (Photo | null)[]
  onImported: () => void
  onClose: () => void
}) {
  const { api } = Route.useRouteContext()
  const { scan: _, ...filters } = Route.useSearch()
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const { control, handleSubmit } = useForm<FormInput, unknown, FormOutput>({
    resolver: zodResolver(formSchema),
    defaultValues: toDefaults(scan),
  })
  const company = useWatch({ control, name: 'company' })

  const mutation = useMutation({
    mutationFn: (body: BusinessCardImport) => importCard(api, { ...body, scan_id: scanId }),
    onSuccess: async (contact) => {
      onImported()
      // Not awaited: the list is not on screen, and the contact should be.
      void queryClient.invalidateQueries({ queryKey: cardScansQuery(api).queryKey })
      queryClient.setQueryData(contactQuery(api, contact.id).queryKey, contact)
      await invalidateContacts(queryClient)
      await navigate({ to: '/contacts/$contactId', params: { contactId: contact.id }, search: filters, replace: true })
    },
  })

  // "New company" is always offered: a brand printed without GmbH or e.U.
  // may not have been read as a company, and the operator knows better.
  const companyOptions: { value: CompanyChoice; label: string }[] = [
    { value: 'existing', label: 'On file' },
    { value: 'new', label: 'New company' },
    { value: 'none', label: 'No company' },
  ]

  return (
    <form className="panel form" onSubmit={handleSubmit((values) => mutation.mutate(toBody(values)))} noValidate>
      <p className="muted">Check what was read against the card and correct anything that is off.</p>
      {/* The card itself, to check the fields against. */}
      <div className="card-sides card-sides-review">
        {photos.map(
          (photo, i) =>
            photo && (
              <div key={photo.url} className="card-side-preview">
                <img src={photo.url} alt={i === 0 ? 'Front of the card' : 'Back of the card'} />
              </div>
            ),
        )}
      </div>
      {/* What this read cost, to check against the price list while the
          model choice is still being settled. */}
      <p className="scan-usage muted">
        Read by <code>{scan.usage.model}</code> · {tokens(scan.usage.input_tokens)} input,{' '}
        {tokens(scan.usage.output_tokens)} output tokens
      </p>

      <fieldset className="form-section">
        <legend>Person</legend>
        <div className="form-row">
          <FormTextField control={control} name="name" label="Name" autoFocus />
          <FormTextField control={control} name="job_title" label="Job title" />
        </div>
        <div className="form-row">
          <FormTextField control={control} name="email" label="Email" type="email" />
          <FormTextField control={control} name="email_secondary" label="Second email" type="email" />
        </div>
        <div className="form-row">
          <FormTextField control={control} name="phone" label="Phone" type="tel" />
          <FormTextField control={control} name="phone_secondary" label="Second phone" type="tel" />
        </div>
        <FormTextField control={control} name="website" label="Website" />
        <FormTextField control={control} name="street" label="Street" />
        <div className="form-row form-row-3">
          <FormTextField control={control} name="postal_code" label="Postcode" />
          <FormTextField control={control} name="city" label="City" />
          <FormTextField control={control} name="country" label="Country" placeholder="AT" maxLength={2} />
        </div>
        <FormTextField control={control} name="notes" label="Notes" rows={3} />
      </fieldset>

      <fieldset className="form-section">
        <legend>Company</legend>
        {scan.match && (
          <p className="muted">
            {scan.match.matched_on === 'domain'
              ? `${scan.match.name} is already on file with the same domain.`
              : `${scan.match.name} is already on file with the same name.`}
          </p>
        )}
        <Controller
          control={control}
          name="company"
          render={({ field }) => (
            <Segmented label="Company" options={companyOptions} value={field.value} onChange={field.onChange} />
          )}
        />
        {company === 'existing' && (
          <Controller
            control={control}
            name="organization_id"
            render={({ field, fieldState }) => (
              <OrganizationPicker
                value={field.value}
                onChange={field.onChange}
                initialLabel={scan.match?.name ?? null}
                placeholder="Search companies"
                errorMessage={fieldState.error?.message}
              />
            )}
          />
        )}
        {company === 'new' && (
          <>
            <div className="form-row">
              <FormTextField control={control} name="org_name" label="Name" />
              <FormTextField control={control} name="org_domain" label="Domain" placeholder="acme.example" />
            </div>
            <div className="form-row">
              <FormTextField control={control} name="org_email" label="Company email" type="email" />
              <FormTextField control={control} name="org_phone" label="Switchboard" type="tel" />
            </div>
            <FormTextField control={control} name="org_address" label="Address" />
          </>
        )}
      </fieldset>

      {mutation.error && (
        <p className="form-error" role="alert">
          {mutation.error.message}
        </p>
      )}

      <div className="form-actions">
        <Button variant="quiet" onPress={onClose}>
          Back to the list
        </Button>
        <Button type="submit" isDisabled={mutation.isPending}>
          {mutation.isPending ? 'Saving…' : 'Save contact'}
        </Button>
      </div>
    </form>
  )
}
