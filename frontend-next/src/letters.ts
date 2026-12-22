import { type QueryClient, queryOptions } from '@tanstack/react-query'
import { type Api, ApiError, unwrap } from './api/client'
import type { LetterRead, LetterSend, LetterUpdate } from './api/types'
import { invalidateDeals } from './deals'
import { saveBlob } from './download'
import { invalidateInteractions } from './interactions'
import { invalidateTasks } from './tasks'

// Letters on a deal (#535): written as Markdown with the fields of a letter
// file, editable until they are marked as sent.

export const isSent = (l: Pick<LetterRead, 'sent_on'>) => l.sent_on != null

export const languageOptions = [
  { value: 'de', label: 'German' },
  { value: 'en', label: 'English' },
] as const

// The subject names a letter in a list; one not written yet has none.
export const letterTitle = (l: Pick<LetterRead, 'subject'>) => l.subject.trim() || 'Untitled letter'

// A deal's letters are few; one page of the API's maximum shows all of them.
const LIST_LIMIT = 200

// Newest first is the server's order.
export const dealLettersQuery = (api: Api, dealId: string) =>
  queryOptions({
    queryKey: ['letters', 'list', { dealId }],
    queryFn: () => unwrap(api.GET('/letters/', { params: { query: { deal_id: dealId, limit: LIST_LIMIT } } })),
  })

export const letterQuery = (api: Api, id: string) =>
  queryOptions({
    queryKey: ['letters', 'detail', id],
    queryFn: () => unwrap(api.GET('/letters/{letter_id}', { params: { path: { letter_id: id } } })),
  })

export const createLetter = (api: Api, dealId: string) =>
  unwrap(api.POST('/letters/', { body: { deal_id: dealId } }))

export const updateLetter = (api: Api, id: string, body: LetterUpdate, version?: number) =>
  unwrap(
    api.PATCH('/letters/{letter_id}', {
      params: { path: { letter_id: id } },
      body: { ...body, version },
    }),
  )

export const sendLetter = (api: Api, id: string, body: LetterSend) =>
  unwrap(api.POST('/letters/{letter_id}/send', { params: { path: { letter_id: id } }, body }))

export const duplicateLetter = (api: Api, id: string) =>
  unwrap(api.POST('/letters/{letter_id}/duplicate', { params: { path: { letter_id: id } } }))

export const deleteLetter = (api: Api, id: string) =>
  unwrap(api.DELETE('/letters/{letter_id}', { params: { path: { letter_id: id } } }))

// The file in the format of briefe/vorlage.md, behind the login: fetched with
// the token as a blob and saved from there, like the data export. The name is
// the one the API proposes.
export async function downloadLetter(api: Api, id: string) {
  const { data, response } = await api.GET('/letters/{letter_id}/markdown', {
    params: { path: { letter_id: id } },
    parseAs: 'blob',
  })
  if (!response.ok) throw new ApiError(response.status, undefined, `Download failed (${response.status})`)
  const name = /filename="([^"]+)"/.exec(response.headers.get('content-disposition') ?? '')?.[1]
  saveBlob(data as unknown as Blob, name ?? 'letter.md')
}

// The finished letter (#536), rendered on the server. A refusal is shown with
// the API's own words: 503 names the setting to configure, 422 says what is
// too long or too deep.
export async function downloadLetterPdf(api: Api, id: string) {
  const { data, error, response } = await api.GET('/letters/{letter_id}/pdf', {
    params: { path: { letter_id: id } },
    parseAs: 'blob',
  })
  if (!response.ok) {
    const detail = (error as { detail?: unknown } | undefined)?.detail
    throw new ApiError(response.status, detail, typeof detail === 'string' ? detail : `PDF download failed (${response.status})`)
  }
  const name = /filename="([^"]+)"/.exec(response.headers.get('content-disposition') ?? '')?.[1]
  saveBlob(data as unknown as Blob, name ?? 'letter.pdf')
}

export const invalidateLetters = (queryClient: QueryClient) => queryClient.invalidateQueries({ queryKey: ['letters'] })

// Sending logs an interaction, moves a draft deal to lead and may file a
// follow-up task, so the screens that show any of them are refreshed.
export const invalidateAfterSend = (queryClient: QueryClient) =>
  Promise.all([
    invalidateLetters(queryClient),
    invalidateDeals(queryClient),
    invalidateInteractions(queryClient),
    invalidateTasks(queryClient),
    queryClient.invalidateQueries({ queryKey: ['metrics'] }),
  ])
