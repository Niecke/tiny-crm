import { zodResolver } from '@hookform/resolvers/zod'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { type ReactNode, useState } from 'react'
import { useForm } from 'react-hook-form'
import { z } from 'zod'
import type { Api } from '../api/client'
import type { UserLetterSenderRead } from '../api/types'
import { letterSenderQuery, requiredLine, requiredUrl, saveLetterSender, showFieldErrors } from '../letterSender'
import { Button } from './ui/Button'
import { FormTextField } from './ui/FormTextField'

const formSchema = z.object({
  inhaber: requiredLine,
  rolle: requiredLine,
  email: requiredLine,
  termin_url: requiredUrl,
})

type FormValues = z.infer<typeof formSchema>

const formValues = (data: UserLetterSenderRead | null): FormValues => ({
  inhaber: data?.inhaber ?? '',
  rolle: data?.rolle ?? '',
  email: data?.email ?? '',
  termin_url: data?.termin_url ?? '',
})

// What the signed-in user's letters are signed with (#591).
export function LetterSenderForm({
  api,
  data,
  cancel,
}: {
  api: Api
  data: UserLetterSenderRead | null
  cancel: ReactNode
}) {
  const queryClient = useQueryClient()
  const { control, handleSubmit, reset, setError } = useForm<FormValues>({
    resolver: zodResolver(formSchema),
    defaultValues: formValues(data),
  })
  const [onFields, setOnFields] = useState(false)

  const mutation = useMutation({
    mutationFn: (values: FormValues) => saveLetterSender(api, values),
    onMutate: () => setOnFields(false),
    onError: (error) => setOnFields(showFieldErrors(error, setError)),
    onSuccess: (saved) => {
      queryClient.setQueryData(letterSenderQuery(api).queryKey, saved)
      reset(formValues(saved))
    },
  })

  return (
    <form className="panel form" onSubmit={handleSubmit((values) => mutation.mutate(values))} noValidate>
      <FormTextField control={control} name="inhaber" label="Name" />
      <FormTextField control={control} name="rolle" label="Role" />
      <FormTextField control={control} name="email" label="E-mail" type="email" />
      <FormTextField control={control} name="termin_url" label="Booking link" type="url" />

      {mutation.error && !onFields && (
        <p className="form-error" role="alert">
          {mutation.error.message}
        </p>
      )}
      {mutation.isSuccess && !mutation.isPending && (
        <p className="muted" role="status">
          Saved.
        </p>
      )}

      <div className="form-actions">
        {cancel}
        <Button type="submit" isDisabled={mutation.isPending}>
          {mutation.isPending ? 'Saving…' : 'Save'}
        </Button>
      </div>
    </form>
  )
}
