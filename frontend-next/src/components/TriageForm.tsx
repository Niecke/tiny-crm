import { zodResolver } from '@hookform/resolvers/zod'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useRouteContext } from '@tanstack/react-router'
import { useState } from 'react'
import { Controller, useForm, useWatch } from 'react-hook-form'
import { z } from 'zod'
import type { CaptureConvert, CaptureRead, ContactRead } from '../api/types'
import { convertCapture, dismissCapture, invalidateAfterCapture } from '../captures'
import { useDuplicateContacts } from '../contacts'
import { DuplicateWarning } from './DuplicateWarning'
import { ContactPicker, OrganizationPicker } from './RecordPickers'
import { Button } from './ui/Button'
import { Checkbox } from './ui/Checkbox'
import { FormTextField } from './ui/FormTextField'
import { Modal } from './ui/Modal'
import { Segmented } from './ui/Segmented'

// Working one capture in the inbox: who they are (a new contact or one you
// already have), optionally the lead it opens and the message you sent — one
// request. Used by routes/_authed/inbox/$captureId.tsx.

const formSchema = z
  .object({
    mode: z.enum(['new', 'existing']),
    contactId: z.string().nullable(),
    name: z.string().trim(),
    jobTitle: z.string().trim(),
    email: z.string().trim(),
    website: z.string().trim(),
    organizationId: z.string().nullable(),
    openDeal: z.boolean(),
    dealTitle: z.string().trim(),
    logMessage: z.boolean(),
    subject: z.string().trim(),
    messageNotes: z.string().trim(),
  })
  // Which fields are required depends on the choices above, so the rules live
  // here rather than on the fields.
  .superRefine((v, ctx) => {
    if (v.mode === 'new' && !v.name) ctx.addIssue({ code: 'custom', path: ['name'], message: 'Name is required.' })
    if (v.mode === 'new' && v.email && !z.email().safeParse(v.email).success) {
      ctx.addIssue({ code: 'custom', path: ['email'], message: 'Enter a valid email address.' })
    }
    if (v.mode === 'existing' && !v.contactId) {
      ctx.addIssue({ code: 'custom', path: ['contactId'], message: 'Pick the contact this is.' })
    }
    if (v.openDeal && !v.dealTitle) {
      ctx.addIssue({ code: 'custom', path: ['dealTitle'], message: 'The lead needs a title.' })
    }
    if (v.logMessage && !v.subject) {
      ctx.addIssue({ code: 'custom', path: ['subject'], message: 'The message needs a subject.' })
    }
  })

type FormValues = z.infer<typeof formSchema>

// Filled from what the capture already knows, so the common case — a new
// person, a lead, "I wrote to them" — is one click.
const defaultsFor = (capture: CaptureRead): FormValues => {
  const name = capture.name ?? ''
  return {
    mode: 'new',
    contactId: null,
    name,
    jobTitle: '',
    email: '',
    // The captured link is almost always the person's profile.
    website: capture.url ?? '',
    organizationId: null,
    openDeal: true,
    dealTitle: name ? `Outreach – ${name}` : 'Outreach',
    logMessage: true,
    subject: name ? `Wrote to ${name}` : 'Wrote to them',
    messageNotes: '',
  }
}

const toBody = (v: FormValues): CaptureConvert => ({
  ...(v.mode === 'existing'
    ? { contact_id: v.contactId }
    : {
        contact: {
          name: v.name,
          job_title: v.jobTitle || null,
          email: v.email || null,
          website: v.website || null,
          organization_id: v.organizationId,
          lifecycle_status: 'lead',
          tags: [],
        },
      }),
  deal: v.openDeal ? { title: v.dealTitle } : null,
  interaction: v.logMessage ? { kind: 'email', subject: v.subject, notes: v.messageNotes || null } : null,
})

// The decision on one capture. `advance` is where a worked capture leads —
// the next one waiting, or back to the inbox — which only the page knows.
export function TriageForm({
  capture,
  hasNext,
  advance,
}: {
  capture: CaptureRead
  hasNext: boolean
  advance: (flash: string) => Promise<unknown>
}) {
  const { api } = useRouteContext({ from: '/_authed' })
  const queryClient = useQueryClient()
  const [confirmDismiss, setConfirmDismiss] = useState(false)
  // The match taken from the duplicate warning, so the picker opens showing it.
  const [picked, setPicked] = useState<{ id: string; name: string } | null>(null)

  const { control, handleSubmit, setValue } = useForm<FormValues>({
    resolver: zodResolver(formSchema),
    defaultValues: defaultsFor(capture),
  })
  const [mode, openDeal, logMessage, name, email] = useWatch({
    control,
    name: ['mode', 'openDeal', 'logMessage', 'name', 'email'],
  })
  // Asked only while filing a new person: that is when a second copy is made.
  const duplicates = useDuplicateContacts(api, mode === 'new' ? name : '', mode === 'new' ? email : '')

  const takeExisting = (contact: ContactRead) => {
    setPicked({ id: contact.id, name: contact.name })
    setValue('contactId', contact.id)
    setValue('mode', 'existing')
  }

  const convert = useMutation({
    mutationFn: (values: FormValues) => convertCapture(api, capture.id, toBody(values)),
    onSuccess: async (result) => {
      await invalidateAfterCapture(queryClient, true)
      await advance(result.deal ? `${result.contact.name} is a lead.` : `${result.contact.name} is filed.`)
    },
  })

  const dismiss = useMutation({
    mutationFn: () => dismissCapture(api, capture.id),
    onSuccess: async () => {
      setConfirmDismiss(false)
      await invalidateAfterCapture(queryClient)
      await advance(`Dismissed ${capture.name ?? capture.raw}.`)
    },
  })

  const busy = convert.isPending || dismiss.isPending

  return (
    <form className="panel form" onSubmit={handleSubmit((v) => convert.mutate(v))} noValidate>
      <Controller
        control={control}
        name="mode"
        render={({ field }) => (
          <Segmented
            label="Who is this"
            value={field.value}
            onChange={field.onChange}
            options={[
              { value: 'new', label: 'New person' },
              { value: 'existing', label: 'Already a contact' },
            ]}
          />
        )}
      />

      {mode === 'existing' ? (
        <Controller
          control={control}
          name="contactId"
          render={({ field, fieldState }) => (
            <ContactPicker
              key={picked?.id}
              value={field.value}
              onChange={field.onChange}
              initialLabel={picked?.id === field.value ? picked.name : null}
              errorMessage={fieldState.error?.message}
            />
          )}
        />
      ) : (
        <>
          <FormTextField control={control} name="name" label="Name" autoFocus />
          <div className="form-row">
            <FormTextField control={control} name="jobTitle" label="Job title" />
            <Controller
              control={control}
              name="organizationId"
              render={({ field }) => <OrganizationPicker value={field.value} onChange={field.onChange} />}
            />
          </div>
          <div className="form-row">
            <FormTextField control={control} name="email" label="Email" type="email" />
            <FormTextField control={control} name="website" label="Website" />
          </div>
          <DuplicateWarning
            matches={duplicates}
            action={(contact) => (
              <Button variant="quiet" onPress={() => takeExisting(contact)}>
                Use this contact
              </Button>
            )}
          />
        </>
      )}

      <Controller
        control={control}
        name="openDeal"
        render={({ field }) => (
          <Checkbox isSelected={field.value} onChange={field.onChange} description="Puts them on the pipeline board.">
            Open a deal at stage Lead
          </Checkbox>
        )}
      />
      {openDeal && <FormTextField control={control} name="dealTitle" label="Deal title" />}

      <Controller
        control={control}
        name="logMessage"
        render={({ field }) => (
          <Checkbox
            isSelected={field.value}
            onChange={field.onChange}
            description="Recorded as an email sent now, in the activity log."
          >
            Log the message you sent
          </Checkbox>
        )}
      />
      {logMessage && (
        <>
          <FormTextField control={control} name="subject" label="Subject" />
          <FormTextField control={control} name="messageNotes" label="What you wrote" rows={3} />
        </>
      )}

      {(convert.error || dismiss.error) && (
        <p className="form-error" role="alert">
          {(convert.error ?? dismiss.error)?.message}
        </p>
      )}

      <div className="form-actions">
        <Button variant="quiet" onPress={() => setConfirmDismiss(true)} isDisabled={busy}>
          Dismiss
        </Button>
        <Button type="submit" isDisabled={busy}>
          {convert.isPending ? 'Working…' : hasNext ? 'Convert and go to next' : 'Convert'}
        </Button>
      </div>

      <Modal title="Dismiss this capture?" isOpen={confirmDismiss} onOpenChange={setConfirmDismiss}>
        <p>
          <strong>{capture.name ?? capture.raw}</strong> stays on record as decided against, so the inbox will not
          offer it again.
        </p>
        <div className="form-actions">
          <Button variant="quiet" onPress={() => setConfirmDismiss(false)}>
            Keep it
          </Button>
          <Button onPress={() => dismiss.mutate()} isDisabled={dismiss.isPending}>
            {dismiss.isPending ? 'Dismissing…' : 'Dismiss'}
          </Button>
        </div>
      </Modal>
    </form>
  )
}
