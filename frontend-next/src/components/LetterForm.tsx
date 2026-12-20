import { zodResolver } from '@hookform/resolvers/zod'
import { useEffect } from 'react'
import { Controller, useForm } from 'react-hook-form'
import { z } from 'zod'
import type { LetterRead, LetterUpdate } from '../api/types'
import { formatDay } from '../format'
import { isSent, languageOptions } from '../letters'
import { Markdown } from './Markdown'
import { Button } from './ui/Button'
import { Checkbox } from './ui/Checkbox'
import { DatePicker } from './ui/DatePicker'
import { FormTextField } from './ui/FormTextField'
import { MarkdownField } from './ui/MarkdownField'
import { Select } from './ui/Select'

// Limits of schemas/letter.py: a value is one line in the letter file.
const line = z.string().trim().max(300, 'At most 300 characters.')
const formSchema = z.object({
  recipient_company: line,
  recipient_contact: line,
  recipient_address: line,
  recipient_city: line,
  subject: line,
  letter_date: z.string(),
  language: z.enum(['', 'de', 'en']),
  qr_code: z.boolean(),
  qr_url: line.refine((v) => v === '' || /^https?:\/\//.test(v), 'A link starting with http:// or https://.'),
  created_by: line,
  body: z.string().max(20_000, 'At most 20,000 characters.'),
})

type FormInput = z.input<typeof formSchema>
type FormOutput = z.output<typeof formSchema>

const toDefaults = (l: LetterRead): FormInput => ({
  recipient_company: l.recipient_company,
  recipient_contact: l.recipient_contact ?? '',
  recipient_address: l.recipient_address ?? '',
  recipient_city: l.recipient_city ?? '',
  subject: l.subject,
  letter_date: l.letter_date ?? '',
  language: l.language ?? '',
  qr_code: l.qr_code,
  qr_url: l.qr_url ?? '',
  created_by: l.created_by ?? '',
  body: l.body,
})

// Every field is sent, so a cleared one is cleared on the server.
const toBody = (v: FormOutput): LetterUpdate => ({
  recipient_company: v.recipient_company,
  recipient_contact: v.recipient_contact || null,
  recipient_address: v.recipient_address || null,
  recipient_city: v.recipient_city || null,
  subject: v.subject,
  letter_date: v.letter_date || null,
  language: v.language || null,
  qr_code: v.qr_code,
  qr_url: v.qr_url || null,
  created_by: v.created_by || null,
  body: v.body,
})

// The letter as the editor of #535: the fields of a letter file, then the text
// as Markdown with a preview. A sent letter is shown as text, with no inputs.
export function LetterForm({
  letter,
  onSubmit,
  onDirtyChange,
  pending,
  error,
}: {
  letter: LetterRead
  onSubmit: (body: LetterUpdate) => void
  // So the page can hold back "Mark as sent" while there is something unsaved.
  onDirtyChange?: (dirty: boolean) => void
  pending: boolean
  error: Error | null
}) {
  if (isSent(letter)) return <SentLetter letter={letter} />
  return <Editor letter={letter} onSubmit={onSubmit} onDirtyChange={onDirtyChange} pending={pending} error={error} />
}

function Editor({
  letter,
  onSubmit,
  onDirtyChange,
  pending,
  error,
}: {
  letter: LetterRead
  onSubmit: (body: LetterUpdate) => void
  onDirtyChange?: (dirty: boolean) => void
  pending: boolean
  error: Error | null
}) {
  const { control, handleSubmit, formState } = useForm<FormInput, unknown, FormOutput>({
    resolver: zodResolver(formSchema),
    defaultValues: toDefaults(letter),
  })
  const { isDirty } = formState
  useEffect(() => onDirtyChange?.(isDirty), [isDirty, onDirtyChange])

  return (
    <form className="panel form" onSubmit={handleSubmit((values) => onSubmit(toBody(values)))} noValidate>
      <fieldset className="form-section">
        <legend>Recipient</legend>
        <FormTextField control={control} name="recipient_company" label="Company" />
        <FormTextField
          control={control}
          name="recipient_contact"
          label="Contact line"
          description="As printed above the address, e.g. “z. H. Frau Erika Muster”."
        />
        <div className="form-row">
          <FormTextField control={control} name="recipient_address" label="Street" />
          <FormTextField control={control} name="recipient_city" label="Postcode and city" />
        </div>
      </fieldset>

      <fieldset className="form-section">
        <legend>Letter</legend>
        <FormTextField control={control} name="subject" label="Subject" />
        <div className="form-row">
          <Controller
            control={control}
            name="letter_date"
            render={({ field }) => (
              <DatePicker
                label="Date"
                value={field.value}
                onChange={field.onChange}
                description={field.value ? undefined : 'Empty: the day it is sent.'}
              />
            )}
          />
          <Controller
            control={control}
            name="language"
            render={({ field }) => (
              <Select
                label="Language"
                options={[...languageOptions]}
                value={field.value}
                onChange={field.onChange}
                emptyLabel="German (default)"
              />
            )}
          />
        </div>
        <div className="form-row">
          <Controller
            control={control}
            name="qr_code"
            render={({ field }) => (
              <Checkbox isSelected={field.value} onChange={field.onChange}>
                QR code
              </Checkbox>
            )}
          />
          <FormTextField control={control} name="qr_url" label="QR code link" inputMode="url" />
        </div>
        <FormTextField control={control} name="created_by" label="Written by" />
        <Controller
          control={control}
          name="body"
          render={({ field, fieldState }) => (
            <>
              <MarkdownField
                label="Text"
                value={field.value}
                onChange={field.onChange}
                onBlur={field.onBlur}
                inputRef={field.ref}
                rows={20}
              />
              {fieldState.error && <p className="form-error">{fieldState.error.message}</p>}
            </>
          )}
        />
      </fieldset>

      {error && (
        <p className="form-error" role="alert">
          {error.message}
        </p>
      )}

      <div className="form-actions">
        <Button type="submit" isDisabled={pending}>
          {pending ? 'Saving…' : 'Save'}
        </Button>
      </div>
    </form>
  )
}

function SentLetter({ letter: l }: { letter: LetterRead }) {
  return (
    <div className="panel form letter-sent">
      <p className="muted">
        Sent on {formatDay(l.sent_on ?? '')}. A sent letter is the record of what went out and cannot be changed.
      </p>
      <dl className="letter-meta">
        <div className="fact">
          <dt>To</dt>
          <dd>
            {[l.recipient_company, l.recipient_contact, l.recipient_address, l.recipient_city]
              .filter(Boolean)
              .map((part) => (
                <span key={part} className="letter-address-line">
                  {part}
                </span>
              ))}
          </dd>
        </div>
        <div className="fact">
          <dt>Subject</dt>
          <dd>{l.subject}</dd>
        </div>
        {l.letter_date && (
          <div className="fact">
            <dt>Date</dt>
            <dd>{formatDay(l.letter_date)}</dd>
          </div>
        )}
        <div className="fact">
          <dt>Language</dt>
          <dd>{l.language === 'en' ? 'English' : 'German'}</dd>
        </div>
        <div className="fact">
          <dt>QR code</dt>
          <dd>{l.qr_code ? (l.qr_url ?? 'Yes') : 'No'}</dd>
        </div>
        {l.created_by && (
          <div className="fact">
            <dt>Written by</dt>
            <dd>{l.created_by}</dd>
          </div>
        )}
      </dl>
      <Markdown>{l.body}</Markdown>
    </div>
  )
}
