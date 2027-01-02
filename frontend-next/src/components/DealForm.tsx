import { zodResolver } from '@hookform/resolvers/zod'
import { type ReactNode, useState } from 'react'
import { Controller, useForm, useWatch } from 'react-hook-form'
import { z } from 'zod'
import type { DealCreate, DealRead } from '../api/types'
import { sourceOptions } from '../contacts'
import {
  cpvTypeOptions,
  fitOptions,
  formatMoney,
  fromTriState,
  IN_PLAY,
  isDecided,
  lostCategoryOptions,
  procedureOptions,
  type Stage,
  stageOptions,
  toTriState,
  triStateOptions,
  unitOptions,
  valueTypeOptions,
} from '../deals'
import { fromLocalDateTime, toLocalDateTime } from '../format'
import { ContactPicker, OrganizationPicker } from './RecordPickers'
import { Button } from './ui/Button'
import { Checkbox } from './ui/Checkbox'
import { DatePicker } from './ui/DatePicker'
import { FormTextField } from './ui/FormTextField'
import { Segmented } from './ui/Segmented'
import { Select } from './ui/Select'

const optional = z.string().trim()
// Up to 12 digits and 2 decimals (schemas/common.py Money); a comma is what a
// German keyboard types for the point.
const money = optional.refine((v) => v === '' || /^\d{1,12}([.,]\d{1,2})?$/.test(v), 'An amount like 12000 or 850.50.')
const toDecimal = (v: string) => (v ? v.replace(',', '.') : null)

type ValueType = (typeof valueTypeOptions)[number]['value']
type Unit = (typeof unitOptions)[number]['value']

const values = <T extends { value: string }>(options: T[]) => ['', ...options.map((o) => o.value)] as [string, ...string[]]
const triState = z.enum(['', 'yes', 'no'])
const triStateSelect = triStateOptions.map((o) => ({ value: o.value, label: o.label }))

const formSchema = z
  .object({
    title: z.string().trim().min(1, 'Title is required.'),
    value_type: z.enum(['fixed', 'rate_based', 'retainer']),
    fixed_value: money,
    rate: money,
    rate_unit: z.enum(['', 'hour', 'day', 'week', 'month']),
    estimated_volume: money,
    volume_unit: z.enum(['', 'hour', 'day', 'week', 'month']),
    currency: optional.refine((v) => /^[A-Za-z]{3}$/.test(v), 'Three letters, like EUR.'),
    stage: z.enum(stageOptions.map((o) => o.value) as [string, ...string[]]),
    lost_reason: optional,
    lost_category: z.enum(['', ...lostCategoryOptions.map((o) => o.value)]),
    revisit_at: z.string(),
    source: z.enum(['', ...sourceOptions.map((o) => o.value)]),
    expected_close_date: z.string(),
    probability: optional.refine(
      (v) => v === '' || (/^\d{1,3}$/.test(v) && Number(v) <= 100),
      'A whole percentage from 0 to 100.',
    ),
    contact_id: z.string().nullable(),
    organization_id: z.string().nullable(),
    notes: optional,
    // A public tender (#129). The tender fields are kept while the box is
    // unticked, so ticking it again does not lose them, but only sent with it.
    deal_kind: z.enum(['direct', 'tender']),
    cpv_type: z.enum(values(cpvTypeOptions)),
    procedure: z.enum(values(procedureOptions)),
    submission_deadline: z.string(),
    sme_suitable: triState,
    consortium_allowed: triState,
    multi_role: triState,
    fit: z.enum(values(fitOptions)),
    fit_reason: optional.refine((v) => v.length <= 500, 'One sentence — at most 500 characters.'),
  })
  // The router's pricing rules, reported on the field.
  .refine((v) => v.value_type === 'fixed' || !v.rate || v.rate_unit, {
    path: ['rate_unit'],
    message: 'Per what?',
  })
  .refine((v) => v.value_type === 'fixed' || !v.estimated_volume || v.volume_unit, {
    path: ['volume_unit'],
    message: 'In what?',
  })
  // A verdict without its reason is unusable three months later.
  .refine((v) => v.deal_kind !== 'tender' || !v.fit || v.fit_reason, {
    path: ['fit_reason'],
    message: 'Why? A verdict needs its reason.',
  })

type FormInput = z.input<typeof formSchema>
type FormOutput = z.output<typeof formSchema>

// Every field is sent. The ones that do not belong to the chosen pricing are
// sent as null, so switching a deal from fixed to a day rate clears the old
// contract sum rather than leaving it behind; a lost reason, category and
// revisit date go only with a lost deal.
const toBody = (v: FormOutput, isNew: boolean): DealCreate => {
  const rated = v.value_type !== 'fixed'
  const tender = v.deal_kind === 'tender'
  return {
    title: v.title,
    value_type: v.value_type,
    fixed_value: rated ? null : toDecimal(v.fixed_value),
    rate: rated ? toDecimal(v.rate) : null,
    rate_unit: rated && v.rate ? (v.rate_unit as Unit) : null,
    estimated_volume: rated ? toDecimal(v.estimated_volume) : null,
    volume_unit: rated && v.estimated_volume ? (v.volume_unit as Unit) : null,
    currency: v.currency.toUpperCase(),
    stage: v.stage as DealCreate['stage'],
    lost_reason: v.stage === 'lost' ? v.lost_reason || null : null,
    lost_category: v.stage === 'lost' ? v.lost_category || null : null,
    revisit_at: v.stage === 'lost' ? v.revisit_at || null : null,
    // Left out of a new deal when not chosen, so the API takes it from the
    // contact (#118); sent as null on an edit, so it can be cleared.
    ...(v.source || !isNew ? { source: v.source || null } : {}),
    expected_close_date: v.expected_close_date || null,
    probability: v.probability === '' ? null : Number(v.probability),
    contact_id: v.contact_id,
    organization_id: v.organization_id,
    notes: v.notes || null,
    // A direct deal sends every tender field as null, so unticking the box
    // clears them rather than being refused for keeping them.
    deal_kind: v.deal_kind,
    cpv_type: tender && v.cpv_type ? (v.cpv_type as DealCreate['cpv_type']) : null,
    procedure: tender && v.procedure ? (v.procedure as DealCreate['procedure']) : null,
    submission_deadline: tender && v.submission_deadline ? fromLocalDateTime(v.submission_deadline) : null,
    sme_suitable: tender ? fromTriState(v.sme_suitable) : null,
    consortium_allowed: tender ? fromTriState(v.consortium_allowed) : null,
    multi_role: tender ? fromTriState(v.multi_role) : null,
    fit: tender && v.fit ? (v.fit as DealCreate['fit']) : null,
    fit_reason: tender && v.fit ? v.fit_reason || null : null,
  }
}

const toDefaults = (d: DealRead | undefined, preset: DealPreset): FormInput => ({
  title: d?.title ?? '',
  value_type: d?.value_type ?? 'fixed',
  fixed_value: d?.fixed_value ?? '',
  rate: d?.rate ?? '',
  rate_unit: d?.rate_unit ?? '',
  estimated_volume: d?.estimated_volume ?? '',
  volume_unit: d?.volume_unit ?? '',
  currency: d?.currency ?? 'EUR',
  stage: d?.stage ?? 'lead',
  lost_reason: d?.lost_reason ?? '',
  lost_category: d?.lost_category ?? '',
  revisit_at: d?.revisit_at ?? '',
  source: d?.source ?? '',
  expected_close_date: d?.expected_close_date ?? '',
  // A decided deal's 100/0 is pinned by the server, not typed: prefilling it
  // would send it back as a typed estimate when the deal is reopened here.
  probability: d?.probability != null && !isDecided(d.stage) ? String(d.probability) : '',
  contact_id: d ? (d.contact_id ?? null) : (preset.contact?.id ?? null),
  organization_id: d ? (d.organization_id ?? null) : (preset.organization?.id ?? null),
  notes: d?.notes ?? '',
  deal_kind: d?.deal_kind ?? preset.dealKind ?? 'direct',
  cpv_type: d?.cpv_type ?? '',
  procedure: d?.procedure ?? '',
  submission_deadline: d?.submission_deadline ? toLocalDateTime(d.submission_deadline) : '',
  sme_suitable: toTriState(d?.sme_suitable),
  consortium_allowed: toTriState(d?.consortium_allowed),
  multi_role: toTriState(d?.multi_role),
  fit: d?.fit ?? '',
  fit_reason: d?.fit_reason ?? '',
})

export type DealPreset = {
  contact?: { id: string; name: string }
  organization?: { id: string; name: string }
  dealKind?: 'direct' | 'tender'
}

const unitSelect = unitOptions.map((u) => ({ value: u.value, label: u.label }))

export function DealForm({
  initial,
  preset = {},
  onSubmit,
  submitLabel,
  pending,
  error,
  cancel,
}: {
  initial?: DealRead
  preset?: DealPreset
  onSubmit: (body: DealCreate) => void
  submitLabel: string
  pending: boolean
  error: Error | null
  cancel: ReactNode
}) {
  const { control, handleSubmit, setValue, getValues } = useForm<FormInput, unknown, FormOutput>({
    resolver: zodResolver(formSchema),
    defaultValues: toDefaults(initial, preset),
  })
  const [valueType, stage, rate, rateUnit, volume, volumeUnit, currency, dealKind] = useWatch({
    control,
    name: ['value_type', 'stage', 'rate', 'rate_unit', 'estimated_volume', 'volume_unit', 'currency', 'deal_kind'],
  })
  const tender = dealKind === 'tender'
  const rated = valueType !== 'fixed'
  const decided = isDecided(stage)
  // The organization taken from a picked contact. The picker reads its label
  // once, so `round` remounts it, also for the same organization twice.
  const [filled, setFilled] = useState<{ name: string; round: number }>()

  // How the total will come out, as the database computes it: rate × volume
  // when the units agree, nothing when they do not.
  let hint: string | null = null
  if (rated && rate && rateUnit) {
    const unit = unitOptions.find((u) => u.value === rateUnit)
    if (!volume) hint = 'No volume estimate: an open-ended engagement, forecast by its rate.'
    else if (volumeUnit && volumeUnit !== rateUnit)
      hint = `Estimated in ${unitOptions.find((u) => u.value === volumeUnit)?.plural} at a ${unit?.label} rate — no total derived.`
    else if (/^\d+([.,]\d+)?$/.test(rate) && /^\d+([.,]\d+)?$/.test(volume)) {
      const total = (Number(rate.replace(',', '.')) * Number(volume.replace(',', '.'))).toFixed(2)
      hint = `Expected value about ${formatMoney(total, currency.toUpperCase() || 'EUR')}.`
    }
  }

  return (
    <form className="panel form" onSubmit={handleSubmit((values) => onSubmit(toBody(values, !initial)))} noValidate>
      <FormTextField control={control} name="title" label="Title" autoFocus />
      <Controller
        control={control}
        name="deal_kind"
        render={({ field }) => (
          <Checkbox
            isSelected={field.value === 'tender'}
            onChange={(on) => field.onChange(on ? 'tender' : 'direct')}
            description="An Ausschreibung: a submission deadline and a bid/no-bid verdict."
          >
            Public tender
          </Checkbox>
        )}
      />

      {tender && (
        <fieldset className="form-section">
          <legend>Tender</legend>
          <Controller
            control={control}
            name="submission_deadline"
            render={({ field }) => (
              <DatePicker
                label="Submission deadline"
                withTime
                value={field.value}
                onChange={field.onChange}
                description={field.value ? 'In the morning briefing from two weeks before.' : 'Not known yet.'}
              />
            )}
          />
          <div className="form-row">
            <Controller
              control={control}
              name="procedure"
              render={({ field }) => (
                <Select
                  label="Procedure"
                  options={procedureOptions}
                  emptyLabel="Not known"
                  value={field.value as never}
                  onChange={field.onChange}
                />
              )}
            />
            <Controller
              control={control}
              name="cpv_type"
              render={({ field }) => (
                <Select
                  label="Type"
                  options={cpvTypeOptions}
                  emptyLabel="Not known"
                  value={field.value as never}
                  onChange={field.onChange}
                />
              )}
            />
          </div>
          <div className="form-row">
            {(
              [
                ['sme_suitable', 'SME suitable'],
                ['consortium_allowed', 'Consortium (ARGE) allowed'],
                ['multi_role', 'Several roles'],
              ] as const
            ).map(([name, label]) => (
              <Controller
                key={name}
                control={control}
                name={name}
                render={({ field }) => (
                  <Select
                    label={label}
                    options={triStateSelect}
                    emptyLabel="Unknown"
                    value={field.value}
                    onChange={field.onChange}
                  />
                )}
              />
            ))}
          </div>
          <Controller
            control={control}
            name="fit"
            render={({ field }) => (
              <Select
                label="Fit"
                options={fitOptions}
                emptyLabel="Not decided"
                value={field.value as never}
                onChange={field.onChange}
              />
            )}
          />
          <FormTextField
            control={control}
            name="fit_reason"
            label="Why"
            rows={2}
            description="One sentence. Required with a verdict."
          />
        </fieldset>
      )}

      <fieldset className="form-section">
        <legend>Value</legend>
        <div className="form-row">
          <Controller
            control={control}
            name="value_type"
            render={({ field }) => (
              <div className="field">
                <span className="field-label" aria-hidden="true">
                  Priced as
                </span>
                <Segmented
                  label="Priced as"
                  value={field.value}
                  onChange={(v: ValueType) => {
                    field.onChange(v)
                    // A rate needs a unit; start from the usual one, and count
                    // the volume in the same unit.
                    if (v !== 'fixed' && !getValues('rate_unit')) {
                      const unit = v === 'retainer' ? 'month' : 'day'
                      setValue('rate_unit', unit)
                      if (!getValues('volume_unit')) setValue('volume_unit', unit)
                    }
                  }}
                  options={valueTypeOptions.map((o) => ({
                    value: o.value,
                    label: o.label,
                  }))}
                />
              </div>
            )}
          />
          <FormTextField control={control} name="currency" label="Currency" maxLength={3} />
        </div>

        {rated ? (
          <>
            <div className="form-row">
              <FormTextField control={control} name="rate" label="Rate" inputMode="decimal" />
              <Controller
                control={control}
                name="rate_unit"
                render={({ field, fieldState }) => (
                  <Select
                    label="Per"
                    options={unitSelect}
                    value={field.value}
                    onChange={(v) => {
                      field.onChange(v)
                      // The volume is usually counted in the unit billed.
                      if (!getValues('volume_unit')) setValue('volume_unit', v)
                    }}
                    errorMessage={fieldState.error?.message}
                  />
                )}
              />
            </div>
            <div className="form-row">
              <FormTextField
                control={control}
                name="estimated_volume"
                label="Estimated volume"
                inputMode="decimal"
                description="Optional. Leave empty for open-ended work."
              />
              <Controller
                control={control}
                name="volume_unit"
                render={({ field, fieldState }) => (
                  <Select
                    label="In"
                    options={unitSelect}
                    value={field.value}
                    onChange={field.onChange}
                    errorMessage={fieldState.error?.message}
                  />
                )}
              />
            </div>
            {hint && <p className="muted small">{hint}</p>}
          </>
        ) : (
          <FormTextField control={control} name="fixed_value" label="Contract sum" inputMode="decimal" />
        )}
      </fieldset>

      <fieldset className="form-section">
        <legend>Pipeline</legend>
        <div className="form-row">
          <Controller
            control={control}
            name="stage"
            render={({ field }) => (
              <Select label="Stage" options={stageOptions} value={field.value as never} onChange={field.onChange} />
            )}
          />
          <FormTextField
            control={control}
            name="probability"
            label="Probability (%)"
            inputMode="numeric"
            isDisabled={decided}
            description={
              decided
                ? `Fixed at ${stage === 'lost' ? 0 : 100}% once the deal is decided.`
                : IN_PLAY.includes(stage as Stage)
                  ? 'Leave empty to use the stage default.'
                  : undefined
            }
          />
        </div>
        {stage === 'lost' && (
          <>
            <div className="form-row">
              <Controller
                control={control}
                name="lost_category"
                render={({ field }) => (
                  <Select
                    label="Lost category"
                    options={lostCategoryOptions}
                    value={field.value}
                    onChange={field.onChange}
                    emptyLabel="Not filed"
                  />
                )}
              />
              <Controller
                control={control}
                name="revisit_at"
                render={({ field }) => (
                  <DatePicker
                    label="Revisit on"
                    value={field.value}
                    onChange={field.onChange}
                    description="Optional. The briefing brings it back on that day."
                  />
                )}
              />
            </div>
            <FormTextField control={control} name="lost_reason" label="Lost because" rows={2} />
          </>
        )}
        <Controller
          control={control}
          name="expected_close_date"
          render={({ field }) => (
            <DatePicker
              label={decided ? 'Was expected to close' : 'Expected close'}
              value={field.value}
              onChange={field.onChange}
              description={field.value ? undefined : 'No forecast.'}
            />
          )}
        />
      </fieldset>

      <fieldset className="form-section">
        <legend>With</legend>
        <div className="form-row">
          <Controller
            control={control}
            name="organization_id"
            render={({ field }) => (
              <OrganizationPicker
                key={filled?.round}
                label={tender ? 'Contracting authority' : 'Organization'}
                value={field.value}
                onChange={field.onChange}
                initialLabel={filled?.name ?? initial?.organization_name ?? preset.organization?.name}
              />
            )}
          />
          <Controller
            control={control}
            name="contact_id"
            render={({ field }) => (
              <ContactPicker
                value={field.value}
                onChange={field.onChange}
                initialLabel={initial?.contact_name ?? preset.contact?.name}
                onPick={(contact) => {
                  // Only into an empty field: a chosen organization stays.
                  if (getValues('organization_id') || !contact.organization_id) return
                  setValue('organization_id', contact.organization_id, { shouldDirty: true })
                  setFilled((f) => ({ name: contact.organization_name ?? '', round: (f?.round ?? 0) + 1 }))
                }}
              />
            )}
          />
        </div>
        <Controller
          control={control}
          name="source"
          render={({ field }) => (
            <Select
              label="Source"
              options={sourceOptions}
              value={field.value}
              onChange={field.onChange}
              // Left empty, a new deal takes its contact's source on the server.
              emptyLabel={initial ? 'Unknown' : 'From contact'}
            />
          )}
        />
        <FormTextField control={control} name="notes" label="Notes" rows={10} />
      </fieldset>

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
