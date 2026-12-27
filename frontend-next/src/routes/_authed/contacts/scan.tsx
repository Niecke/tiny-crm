import { zodResolver } from '@hookform/resolvers/zod'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { createFileRoute, Link, useNavigate, useRouter, useRouterState } from '@tanstack/react-router'
import { useCallback, useEffect, useRef, useState } from 'react'
import { FileTrigger } from 'react-aria-components'
import { Controller, useForm, useWatch } from 'react-hook-form'
import { z } from 'zod'
import type { BusinessCardImport, BusinessCardScan } from '../../../api/types'
import { canStore, cardScanQuery, cardScansQuery, cropPhoto, importCard, scanCard } from '../../../businessCards'
import { type CardFiles, type CardPhoto as Photo, type HeldUpload, useCardUploads } from '../../../cardUploads'
import { contactQuery, invalidateContacts, NO_CHANNEL_BASIS } from '../../../contacts'
import { CardScanList } from '../../../components/CardScanList'
import { OrganizationPicker } from '../../../components/RecordPickers'
import { Button } from '../../../components/ui/Button'
import { FormTextField } from '../../../components/ui/FormTextField'
import { Segmented } from '../../../components/ui/Segmented'
import { invalidateDocuments } from '../../../documents'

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
  const router = useRouter()
  const fromList = useRouterState({ select: (s) => s.location.state.fromScanList })
  const queryClient = useQueryClient()
  const [front, setFront] = usePhoto()
  const [back, setBack] = usePhoto()
  const uploads = useCardUploads()

  const upload = useMutation({
    mutationFn: ({ front, back }: CardFiles) => scanCard(api, front, back),
    onSuccess: ({ scan, sent }, files) => {
      uploads.keep(scan.id, files, sent)
      setFront(null)
      setBack(null)
    },
    // Also after a failure: the server may have taken the card and only the
    // answer got lost, and the list then shows that it did.
    onSettled: () => queryClient.invalidateQueries({ queryKey: cardScansQuery(api).queryKey }),
  })

  const open = (scan: string) =>
    navigate({ to: '/contacts/scan', search: { ...filters, scan }, state: { fromScanList: true } })

  // Back in history to the list the review was opened from, so that the list
  // is not in it twice. A review loaded by its URL has no list to go back to.
  const close = () => {
    if (fromList) router.history.back()
    else void navigate({ to: '/contacts/scan', search: filters, replace: true })
  }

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
          onClose={close}
        />
      ) : (
        <>
          <CardPhotos
            front={front}
            back={back}
            onFront={setFront}
            onBack={setBack}
            onRead={() => front && upload.mutate({ front: front.file, back: back?.file ?? null })}
            pending={upload.isPending}
            error={upload.error}
          />
          <CardScanList
            api={api}
            photos={(id) => uploads.get(id)?.files ?? null}
            onReview={open}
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
        Take a photo of each side, or upload photos you already have. The photos are sent to be read; no contact
        is saved until you have checked the draft, and saving it keeps them as a document on it.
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

// One side's photo. Its object URL holds the whole original file in memory,
// so it is released when the photo is replaced or removed, and when the page
// is left with one still chosen.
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
  return [photo, change] as const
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

// One side as sent to the scan, and the card cut out of it, if it could be.
type Side = { label: 'Front' | 'Back'; original: File; whole: Blob; cropped: Blob | null }

// An image of a blob, its object URL released when it goes or is swapped.
function BlobImage({ blob, alt }: { blob: Blob; alt: string }) {
  const show = useCallback(
    (image: HTMLImageElement) => {
      const url = URL.createObjectURL(blob)
      image.src = url
      return () => URL.revokeObjectURL(url)
    },
    [blob],
  )
  return <img ref={show} alt={alt} />
}

function ReviewSide({
  side,
  whole,
  onToggle,
}: {
  side: Side
  whole: boolean
  onToggle: () => void
}) {
  const shown = whole || !side.cropped ? side.whole : side.cropped
  return (
    <div className="field card-side">
      <div className="card-side-preview">
        <BlobImage blob={shown} alt={`${side.label} of the card`} />
      </div>
      {side.cropped && (
        <div className="card-side-actions">
          <Button variant="quiet" onPress={onToggle} aria-label={`${side.label}: use ${whole ? 'cropped' : 'whole'} photo`}>
            {whole ? 'Use cropped photo' : 'Use whole photo'}
          </Button>
        </div>
      )}
      {!canStore(shown, side.original) && <p className="muted">This side will not be stored: it could not be turned into a JPEG.</p>}
    </div>
  )
}

// Both sides of the held photos, cut to the card; null while that is going on,
// and empty when this tab holds no photos of the scan.
function useSides(held: HeldUpload | undefined, scan: BusinessCardScan | null | undefined) {
  const [sides, setSides] = useState<Side[] | null>(null)
  useEffect(() => {
    if (!scan) return
    let stale = false
    const side = async (label: Side['label'], original: File, whole: Blob, box: number[] | null | undefined) => ({
      label,
      original,
      whole,
      cropped: await cropPhoto(whole, box),
    })
    const all = held ? [side('Front', held.files.front, held.sent.front, scan.front_box)] : []
    if (held?.files.back && held.sent.back) all.push(side('Back', held.files.back, held.sent.back, scan.back_box))
    void Promise.all(all).then((done) => {
      if (!stale) setSides(done)
    })
    return () => {
      stale = true
    }
  }, [held, scan])
  return sides
}

function OpenScan({
  id,
  photos,
  onImported,
  onClose,
}: {
  id: string
  photos: HeldUpload | undefined
  onImported: () => void
  onClose: () => void
}) {
  const { api } = Route.useRouteContext()
  // Only an answer fetched now: a cached one could hold an outdated company match.
  const { data, error, isFetchedAfterMount } = useQuery(cardScanQuery(api, id))
  // As they were on opening: saving drops them while the review is still shown.
  const [held] = useState(photos)
  const sides = useSides(held, data?.scan)

  if (isFetchedAfterMount && data?.scan && sides)
    return (
      <CardReview
        scanId={id}
        scan={data.scan}
        sides={sides}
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
  sides,
  onImported,
  onClose,
}: {
  scanId: string
  scan: BusinessCardScan
  sides: Side[]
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
  // Which sides are stored whole although a crop was found.
  const [wholeSides, setWholeSides] = useState<Side['label'][]>([])
  const chosen = sides.flatMap((side) => {
    const photo = wholeSides.includes(side.label) ? side.whole : (side.cropped ?? side.whole)
    return canStore(photo, side.original) ? [{ label: side.label, photo }] : []
  })

  const mutation = useMutation({
    mutationFn: (body: BusinessCardImport) => {
      const photoOf = (label: Side['label']) => chosen.find((side) => side.label === label)?.photo ?? null
      return importCard(api, { ...body, scan_id: scanId }, { front: photoOf('Front'), back: photoOf('Back') })
    },
    onSuccess: async (contact) => {
      onImported()
      // Not awaited: the list is not on screen, and the contact should be.
      void queryClient.invalidateQueries({ queryKey: cardScansQuery(api).queryKey })
      queryClient.setQueryData(contactQuery(api, contact.id).queryKey, contact)
      await Promise.all([invalidateContacts(queryClient), invalidateDocuments(queryClient)])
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
        {sides.map((side) => (
          <ReviewSide
            key={side.label}
            side={side}
            whole={wholeSides.includes(side.label)}
            onToggle={() =>
              setWholeSides((all) =>
                all.includes(side.label) ? all.filter((l) => l !== side.label) : [...all, side.label],
              )
            }
          />
        ))}
      </div>
      {chosen.length > 0 && <p className="muted">Saving keeps these photos as a document on the contact.</p>}
      {sides.length === 0 && (
        <p className="muted">
          The photos of this card are no longer in this tab, so saving will not keep them on the contact.
        </p>
      )}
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
