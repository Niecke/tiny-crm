import { zodResolver } from '@hookform/resolvers/zod'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { type ReactNode, useState } from 'react'
import { Controller, useForm, useWatch } from 'react-hook-form'
import { z } from 'zod'
import { type Api, ApiError } from '../api/client'
import type { ResearchSettingsRead } from '../api/types'
import {
  deleteResearchSettings,
  researchSettingsQuery,
  saveResearchSettings,
  testResearchSettings,
} from '../research'
import { Button } from './ui/Button'
import { Checkbox } from './ui/Checkbox'
import { ConfirmDialog } from './ui/ConfirmDialog'
import { FormTextField } from './ui/FormTextField'
import { Segmented } from './ui/Segmented'

const formSchema = z.object({
  api_base_url: z.string().trim().min(1, 'The base URL of your provider.'),
  model_name: z.string().trim().min(1, 'The model to ask.'),
  api_key: z.string().trim(),
  remove_api_key: z.boolean(),
  search_provider: z.enum(['none', 'tavily']),
  search_api_key: z.string().trim(),
})

type FormValues = z.infer<typeof formSchema>

// Keys are never read back, so their fields start empty.
const values = (settings: ResearchSettingsRead): FormValues => ({
  api_base_url: settings.api_base_url ?? '',
  model_name: settings.model_name ?? '',
  api_key: '',
  remove_api_key: false,
  search_provider: settings.search_provider ?? 'none',
  search_api_key: '',
})

// The user's own LLM and search provider (#322).
export function ResearchSettingsForm({
  api,
  settings,
  cancel,
}: {
  api: Api
  settings: ResearchSettingsRead
  cancel: ReactNode
}) {
  const queryClient = useQueryClient()
  const { control, handleSubmit, reset, formState } = useForm<FormValues>({
    resolver: zodResolver(formSchema),
    defaultValues: values(settings),
  })
  const provider = useWatch({ control, name: 'search_provider' })
  const removeKey = useWatch({ control, name: 'remove_api_key' })
  const saved = Boolean(settings.api_base_url)
  const [removing, setRemoving] = useState(false)
  const queryKey = researchSettingsQuery(api).queryKey

  const test = useMutation({ mutationFn: () => testResearchSettings(api) })

  const save = useMutation({
    mutationFn: ({ api_key, remove_api_key, search_api_key, ...rest }: FormValues) =>
      // A key left empty is left alone; "" removes it.
      saveResearchSettings(api, {
        ...rest,
        api_key: remove_api_key ? '' : api_key || null,
        search_api_key: search_api_key || null,
      }),
    onSuccess: (next) => {
      queryClient.setQueryData(queryKey, next)
      reset(values(next))
      test.reset()
    },
  })

  const remove = useMutation({
    mutationFn: () => deleteResearchSettings(api),
    onSuccess: () => {
      const empty: ResearchSettingsRead = {
        configured: settings.configured,
        has_api_key: false,
        search_provider: 'none',
        has_search_api_key: false,
      }
      queryClient.setQueryData(queryKey, empty)
      reset(values(empty))
      save.reset()
      test.reset()
      setRemoving(false)
    },
  })

  const tooSoon = test.error instanceof ApiError && test.error.detail === 'TEST_TOO_SOON'

  return (
    <form className="panel form" onSubmit={handleSubmit((v) => save.mutate(v))} noValidate>
      {!settings.configured && (
        <p className="form-error" role="alert">
          This server cannot store keys yet: its operator has to set RESEARCH_ENCRYPTION_KEY.
        </p>
      )}
      <FormTextField
        control={control}
        name="api_base_url"
        label="API base URL"
        type="url"
        placeholder="https://api.example.com/v1"
        description="An OpenAI-compatible endpoint: the part before /chat/completions."
      />
      <FormTextField control={control} name="model_name" label="Model" placeholder="Your provider’s model name" />
      {!removeKey && (
        <FormTextField
          control={control}
          name="api_key"
          label="API key"
          type="password"
          autoComplete="off"
          placeholder={settings.has_api_key ? 'Saved' : ''}
          description={settings.has_api_key ? 'Leave empty to keep the saved key.' : 'Leave empty if your endpoint needs none.'}
        />
      )}
      {settings.has_api_key && (
        <Controller
          control={control}
          name="remove_api_key"
          render={({ field }) => (
            <Checkbox isSelected={field.value} onChange={field.onChange}>
              Remove the saved API key
            </Checkbox>
          )}
        />
      )}
      <div className="field">
        <span className="field-label">Web search</span>
        <Controller
          control={control}
          name="search_provider"
          render={({ field }) => (
            <Segmented
              label="Web search"
              options={[
                { value: 'none', label: 'None' },
                { value: 'tavily', label: 'Tavily' },
              ]}
              value={field.value}
              onChange={field.onChange}
            />
          )}
        />
      </div>
      {provider === 'tavily' && (
        <FormTextField
          control={control}
          name="search_api_key"
          label="Tavily API key"
          type="password"
          autoComplete="off"
          placeholder={settings.has_search_api_key ? 'Saved' : ''}
        />
      )}
      <p className="muted small">
        Research sends the record’s name and contact details (for a contact also the organization’s name and domain) and
        the text of web pages to your AI provider, and search queries with the name to Tavily. Only values found on a page
        are proposed, except industry and country: these are derived from a page and not checked against its text. Without
        web search, only the websites on the record are read.
      </p>

      {(save.error || remove.error) && (
        <p className="form-error" role="alert">
          {(save.error ?? remove.error)?.message}
        </p>
      )}
      {save.isSuccess && !formState.isDirty && (
        <p className="muted" role="status">
          Saved.
        </p>
      )}
      {test.error && (
        <p className="form-error" role="alert">
          {tooSoon ? 'One test a minute. Try again shortly.' : test.error.message}
        </p>
      )}
      {test.data && !formState.isDirty && (
        <ul className="research-test" role="status">
          <Check name="AI provider" result={test.data.llm} />
          {test.data.search && <Check name="Web search" result={test.data.search} />}
        </ul>
      )}

      <div className="form-actions research-actions">
        {saved && (
          <Button variant="quiet" className="form-actions-start" onPress={() => setRemoving(true)}>
            Remove
          </Button>
        )}
        {cancel}
        <Button variant="quiet" onPress={() => test.mutate()} isDisabled={!saved || formState.isDirty || test.isPending}>
          {test.isPending ? 'Testing…' : 'Test connection'}
        </Button>
        <Button type="submit" isDisabled={!settings.configured || save.isPending}>
          {save.isPending ? 'Saving…' : 'Save'}
        </Button>
      </div>

      <ConfirmDialog
        title="Remove AI research settings?"
        isOpen={removing}
        onOpenChange={setRemoving}
        onConfirm={() => remove.mutate()}
        confirmLabel="Remove"
        pendingLabel="Removing…"
        pending={remove.isPending}
        error={remove.error}
      >
        <p>The provider and both keys are deleted. Proposals already made stay.</p>
      </ConfirmDialog>
    </form>
  )
}

function Check({ name, result }: { name: string; result: { ok: boolean; error?: string | null } }) {
  return (
    <li>
      <span className="badge" data-tone={result.ok ? 'success' : 'danger'}>
        {result.ok ? 'Works' : 'Failed'}
      </span>{' '}
      {name}
      {result.error && <span className="muted">: {result.error}</span>}
    </li>
  )
}
