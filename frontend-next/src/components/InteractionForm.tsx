import { zodResolver } from "@hookform/resolvers/zod";
import { useQuery } from "@tanstack/react-query";
import { useRouteContext } from "@tanstack/react-router";
import { type ReactNode, useEffect, useState } from "react";
import { Controller, useForm, useWatch } from "react-hook-form";
import { z } from "zod";
import type { InteractionCreate, InteractionRead } from "../api/types";
import { fromLocalDateTime, splitTags, toLocalDateTime } from "../format";
import { directionOptions, kindOptions, outboundKinds } from "../interactions";
import { dealEnrollmentsQuery, templatesQuery } from "../sequences";
import { type LinkKind, LinksPicker } from "./LinksPicker";
import { Button } from "./ui/Button";
import { Checkbox } from "./ui/Checkbox";
import { DatePicker } from "./ui/DatePicker";
import { FormTagPicker } from "./TagPicker";
import { FormTextField } from "./ui/FormTextField";
import { MarkdownField } from "./ui/MarkdownField";
import { Segmented } from "./ui/Segmented";
import { Select } from "./ui/Select";

const optional = z.string().trim();

const formSchema = z.object({
  kind: z.enum(kindOptions.map((o) => o.value) as [string, ...string[]]),
  direction: z.enum(
    directionOptions.map((o) => o.value) as [string, ...string[]],
  ),
  subject: z.string().trim().min(1, "Subject is required."),
  notes: optional,
  when: z.string().min(1, "When did it happen, or when will it?"),
  duration: optional.refine(
    (v) => v === "" || /^\d+$/.test(v),
    "Whole minutes, or leave it empty.",
  ),
  done: z.boolean(),
  tags: optional,
  contact_ids: z.array(z.string()),
  organization_ids: z.array(z.string()),
  deal_ids: z.array(z.string()),
  project_ids: z.array(z.string()),
  // Only for a new letter or email: what happens next. A follow-up task this
  // many days on, a sequence started on the first deal (#548), or nothing.
  follow_up: z.enum(["task", "sequence", "none"]),
  follow_up_days: optional,
  sequence_template_id: optional,
});

type FormInput = z.input<typeof formSchema>;
type FormOutput = z.output<typeof formSchema>;

const followUpDaysValid = (v: string) =>
  /^\d+$/.test(v) && Number(v) >= 1 && Number(v) <= 365;

// The schema cannot see whether the form edits a record, so the follow-up
// fields are checked here, and only where they are shown.
const withFollowUpCheck = (creating: boolean) =>
  formSchema.superRefine((v, ctx) => {
    if (!creating || !outboundKinds.includes(v.kind)) return;
    if (v.follow_up === "task" && !followUpDaysValid(v.follow_up_days)) {
      ctx.addIssue({
        code: "custom",
        path: ["follow_up_days"],
        message: "Between 1 and 365 days.",
      });
    }
    if (v.follow_up === "sequence") {
      if (v.direction !== "outbound") {
        ctx.addIssue({
          code: "custom",
          path: ["follow_up"],
          message: "A sequence starts from something you sent: set the direction to outbound.",
        });
      } else if (v.deal_ids.length === 0) {
        ctx.addIssue({
          code: "custom",
          path: ["follow_up"],
          message: "Link a deal to start a sequence on it.",
        });
      } else if (!v.sequence_template_id) {
        ctx.addIssue({
          code: "custom",
          path: ["sequence_template_id"],
          message: "Choose a sequence.",
        });
      }
    }
  });

// Every field is sent, and the link lists whole: they replace what is stored,
// so a record unlinked in the form is unlinked on the server. The follow-up
// goes only with a new letter or email: it is an instruction, not a field.
const toBody = (v: FormOutput, creating: boolean): InteractionCreate => ({
  ...(creating && outboundKinds.includes(v.kind) && v.follow_up === "task"
    ? { follow_up_days: Number(v.follow_up_days) }
    : {}),
  ...(creating && outboundKinds.includes(v.kind) && v.follow_up === "sequence"
    ? { sequence_template_id: v.sequence_template_id }
    : {}),
  kind: v.kind as InteractionCreate["kind"],
  direction: v.direction as InteractionCreate["direction"],
  subject: v.subject,
  notes: v.notes || null,
  occurred_at: fromLocalDateTime(v.when),
  duration_minutes: v.duration ? Number(v.duration) : null,
  done: v.done,
  tags: splitTags(v.tags),
  contact_ids: v.contact_ids,
  organization_ids: v.organization_ids,
  deal_ids: v.deal_ids,
  project_ids: v.project_ids,
});

export type InteractionPreset = Partial<Record<`${LinkKind}_id`, string>> & {
  kind?: InteractionCreate["kind"];
  // False where a blank entry should not suggest a follow-up.
  follow_up?: boolean;
};

const nowLocal = () => toLocalDateTime(new Date().toISOString());

// A create proposal's payload may carry the follow-up it asks for; a stored
// record never does.
type FormInitial = InteractionRead & {
  follow_up_days?: number | null;
  sequence_template_id?: string | null;
};

const followUpChoices: { value: "task" | "sequence" | "none"; label: string }[] = [
  { value: "task", label: "Follow-up task" },
  { value: "sequence", label: "Start sequence" },
  { value: "none", label: "Nothing" },
];

const toDefaults = (
  i: FormInitial | undefined,
  preset: InteractionPreset,
  creating: boolean,
): FormInput => ({
  kind: i?.kind ?? preset.kind ?? "note",
  direction: i?.direction ?? "outbound",
  subject: i?.subject ?? "",
  notes: i?.notes ?? "",
  when: i ? toLocalDateTime(i.occurred_at) : nowLocal(),
  duration: i?.duration_minutes != null ? String(i.duration_minutes) : "",
  // A new entry for now has happened; one moved into the future has not.
  done: i?.done ?? true,
  tags: i?.tags.join(", ") ?? "",
  contact_ids: i?.contact_ids ?? (preset.contact_id ? [preset.contact_id] : []),
  organization_ids:
    i?.organization_ids ??
    (preset.organization_id ? [preset.organization_id] : []),
  deal_ids: i?.deal_ids ?? (preset.deal_id ? [preset.deal_id] : []),
  project_ids: i?.project_ids ?? (preset.project_id ? [preset.project_id] : []),
  // A task for a blank new entry unless the preset says otherwise; a proposal
  // keeps what the agent asked for.
  follow_up: !creating
    ? "none"
    : i?.sequence_template_id
      ? "sequence"
      : (i === undefined ? (preset.follow_up ?? true) : i.follow_up_days != null)
        ? "task"
        : "none",
  follow_up_days: i?.follow_up_days != null ? String(i.follow_up_days) : "10",
  sequence_template_id: i?.sequence_template_id ?? "",
});

export function InteractionForm({
  initial,
  creating = initial === undefined,
  preset = {},
  onSubmit,
  submitLabel,
  pending,
  error,
  cancel,
  extraActions,
}: {
  initial?: FormInitial;
  // A new entry, even when prefilled: an agent's create proposal opened for
  // "Save and approve" offers the follow-up like a blank form does.
  creating?: boolean;
  // A new entry opened from a record page starts linked to that record, and
  // "Log this email" also starts it as a mail.
  preset?: InteractionPreset;
  onSubmit: (body: InteractionCreate) => void;
  submitLabel: string;
  pending: boolean;
  error: Error | null;
  cancel: ReactNode;
  extraActions?: ReactNode;
}) {
  const { api } = useRouteContext({ from: "/_authed" });
  const { control, handleSubmit, setValue, getFieldState } = useForm<
    FormInput,
    unknown,
    FormOutput
  >({
    resolver: zodResolver(withFollowUpCheck(creating)),
    defaultValues: toDefaults(initial, preset, creating),
  });
  const when = useWatch({ control, name: "when" });
  const kind = useWatch({ control, name: "kind" });
  const followUp = useWatch({ control, name: "follow_up" });
  const direction = useWatch({ control, name: "direction" });
  const dealIds = useWatch({ control, name: "deal_ids" });
  const templateId = useWatch({ control, name: "sequence_template_id" });
  const offerFollowUp = creating && outboundKinds.includes(kind);
  const firstDeal = dealIds[0];
  // The sequence choices are only fetched once "Start sequence" is picked, and
  // a deal already in a sequence only when there is a deal to ask about.
  const templates = useQuery({
    ...templatesQuery(api),
    enabled: offerFollowUp && followUp === "sequence",
  });
  const dealSequences = useQuery({
    ...dealEnrollmentsQuery(api, firstDeal ?? ""),
    enabled: offerFollowUp && Boolean(firstDeal),
  });
  const alreadyRunning = dealSequences.data?.items.find((e) => e.status === "active");
  // A deal already running a sequence must not get a second task by accident:
  // preselect Nothing, unless the choice was made by hand.
  useEffect(() => {
    if (alreadyRunning && !getFieldState("follow_up").isDirty) {
      setValue("follow_up", "none");
    }
  }, [alreadyRunning, getFieldState, setValue]);
  const templateOptions = (templates.data?.items ?? []).map((t) => ({
    value: t.id,
    label: t.name,
  }));
  const chosenTemplate = templateId || templateOptions[0]?.value || "";
  useEffect(() => {
    if (followUp === "sequence" && !templateId && templateOptions[0]) {
      setValue("sequence_template_id", templateOptions[0].value);
    }
  }, [followUp, templateId, templateOptions, setValue]);
  // Fixed when the form opens, so the hint does not flip while typing.
  const [now] = useState(() => Date.now());
  const future = when ? Date.parse(fromLocalDateTime(when)) > now : false;

  return (
    <form
      className="panel form"
      onSubmit={handleSubmit((values) => onSubmit(toBody(values, creating)))}
      noValidate
    >
      <div className="form-row">
        <Controller
          control={control}
          name="kind"
          render={({ field }) => (
            <Select
              label="Kind"
              options={kindOptions}
              value={field.value as never}
              onChange={field.onChange}
            />
          )}
        />
        <Controller
          control={control}
          name="direction"
          render={({ field }) => (
            <Select
              label="Direction"
              options={directionOptions}
              value={field.value as never}
              onChange={field.onChange}
            />
          )}
        />
      </div>

      <Controller
        control={control}
        name="when"
        render={({ field, fieldState }) => (
          <DatePicker
            label="When"
            withTime
            value={field.value}
            onChange={(v) => {
              field.onChange(v);
              // Planned or logged follows the time, until the checkbox is
              // set by hand.
              if (v && !getFieldState("done").isDirty) {
                setValue(
                  "done",
                  Date.parse(fromLocalDateTime(v)) <= Date.now(),
                );
              }
            }}
            description={
              future
                ? "In the future — this is a planned interaction."
                : "In the past — this goes into the activity log."
            }
            errorMessage={fieldState.error?.message}
          />
        )}
      />

      <FormTextField
        control={control}
        name="subject"
        label="Subject"
        autoFocus
      />

      <Controller
        control={control}
        name="notes"
        render={({ field }) => (
          <MarkdownField
            label="Notes"
            value={field.value ?? ""}
            onChange={field.onChange}
            onBlur={field.onBlur}
            inputRef={field.ref}
            rows={5}
          />
        )}
      />

      <div className="form-row">
        <FormTextField
          control={control}
          name="duration"
          label="Duration (minutes)"
          inputMode="numeric"
        />
        <Controller
          control={control}
          name="done"
          render={({ field }) => (
            <div className="field field-checkbox">
              <Checkbox
                isSelected={field.value}
                onChange={(v) => setValue("done", v, { shouldDirty: true })}
                description="A planned call that took place, or a note on something done."
              >
                Happened
              </Checkbox>
            </div>
          )}
        />
      </div>

      {offerFollowUp && (
        <div className="form-section">
          <Controller
            control={control}
            name="follow_up"
            render={({ field, fieldState }) => (
              <div className="field">
                <span className="field-label">After sending</span>
                <Segmented
                  label="After sending"
                  options={followUpChoices.filter(
                    (o) => o.value !== "sequence" || direction === "outbound",
                  )}
                  value={field.value}
                  onChange={(v) => {
                    field.onChange(v);
                    setValue("follow_up", v, { shouldDirty: true });
                  }}
                />
                {fieldState.error && (
                  <span className="field-error">{fieldState.error.message}</span>
                )}
              </div>
            )}
          />
          {alreadyRunning && (
            <p className="notice" role="status">
              This deal is already in the sequence “{alreadyRunning.template_name}”.
              Starting another is not possible; a follow-up task would run alongside it.
            </p>
          )}
          {followUp === "task" && (
            <FormTextField
              control={control}
              name="follow_up_days"
              label="Follow up in (days)"
              inputMode="numeric"
            />
          )}
          {followUp === "sequence" &&
            (templates.error ? (
              <p className="form-error">{templates.error.message}</p>
            ) : templates.data && templateOptions.length === 0 ? (
              <p className="muted">No sequences yet. Create one under Account → Sequences.</p>
            ) : (
              <Select
                label="Sequence"
                options={templateOptions}
                value={chosenTemplate}
                onChange={(v) => setValue("sequence_template_id", v, { shouldDirty: true })}
              />
            ))}
        </div>
      )}

      <fieldset className="form-section">
        <legend>With and about</legend>
        <div className="form-row">
          <Controller
            control={control}
            name="contact_ids"
            render={({ field }) => (
              <LinksPicker
                kind="contact"
                value={field.value}
                onChange={field.onChange}
              />
            )}
          />
          <Controller
            control={control}
            name="organization_ids"
            render={({ field }) => (
              <LinksPicker
                kind="organization"
                value={field.value}
                onChange={field.onChange}
              />
            )}
          />
        </div>
        <div className="form-row">
          <Controller
            control={control}
            name="deal_ids"
            render={({ field }) => (
              <LinksPicker
                kind="deal"
                value={field.value}
                onChange={field.onChange}
              />
            )}
          />
          <Controller
            control={control}
            name="project_ids"
            render={({ field }) => (
              <LinksPicker
                kind="project"
                value={field.value}
                onChange={field.onChange}
              />
            )}
          />
        </div>
        <FormTagPicker
          control={control}
          name="tags"
          label="Tags"
          description="Separated by commas."
        />
      </fieldset>

      {error && (
        <p className="form-error" role="alert">
          {error.message}
        </p>
      )}

      <div className="form-actions">
        {extraActions && (
          <span className="form-actions-start">{extraActions}</span>
        )}
        {cancel}
        <Button type="submit" isDisabled={pending}>
          {pending ? "Saving…" : submitLabel}
        </Button>
      </div>
    </form>
  );
}
