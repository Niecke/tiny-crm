import { keepPreviousData, type QueryClient, queryOptions } from '@tanstack/react-query'
import { type Api, unwrap } from './api/client'
import type { NoteCreate, NoteUpdate } from './api/types'
import { PAGE_SIZE } from './contacts'

// Notes: free text, written in seconds from anywhere, linked to a contact, an
// organization or a deal at once, later or never.

export type NoteFilters = {
  q?: string
  unlinked?: boolean
  archived?: boolean
  page?: number
}

// What a note can be about, as the API names the three fields.
export type NoteLinkFilter = { contact_id?: string; organization_id?: string; deal_id?: string }

// The longest text a save accepts: NOTE_MAX_LENGTH in the API.
export const NOTE_MAX_LENGTH = 20_000

// Why `body` cannot be saved for its length, if it cannot. Counted as the API
// counts: stripped, in characters and not in UTF-16 units.
export function noteLengthError(body: string): string | undefined {
  const text = body.trim()
  if (text.length <= NOTE_MAX_LENGTH) return undefined
  const length = [...text].length
  if (length <= NOTE_MAX_LENGTH) return undefined
  return `A note can have at most ${NOTE_MAX_LENGTH.toLocaleString()} characters. This one has ${length.toLocaleString()}.`
}

// Newest first, the API's order.
export const notesQuery = (api: Api, { q, unlinked, archived, page = 1 }: NoteFilters) =>
  queryOptions({
    queryKey: ['notes', 'list', { q, unlinked, archived, page }],
    queryFn: () =>
      unwrap(
        api.GET('/notes/', {
          params: {
            query: {
              search: q || undefined,
              unlinked: unlinked || undefined,
              archived: archived || undefined,
              skip: (page - 1) * PAGE_SIZE,
              limit: PAGE_SIZE,
            },
          },
        }),
      ),
    placeholderData: keepPreviousData,
  })

export const noteQuery = (api: Api, id: string) =>
  queryOptions({
    queryKey: ['notes', 'detail', id],
    queryFn: () => unwrap(api.GET('/notes/{note_id}', { params: { path: { note_id: id } } })),
  })

// The notes on one record page.
export const linkedNotesQuery = (api: Api, link: NoteLinkFilter, page = 1) =>
  queryOptions({
    queryKey: ['notes', 'linked', link, page],
    queryFn: () =>
      unwrap(
        api.GET('/notes/', { params: { query: { ...link, skip: (page - 1) * PAGE_SIZE, limit: PAGE_SIZE } } }),
      ),
    placeholderData: keepPreviousData,
  })

export const createNote = (api: Api, body: NoteCreate) => unwrap(api.POST('/notes/', { body }))

// `version` makes the save conditional — see useEditVersion (#142).
export const updateNote = (api: Api, id: string, body: NoteUpdate, version?: number) =>
  unwrap(api.PATCH('/notes/{note_id}', { params: { path: { note_id: id } }, body: { ...body, version } }))

export const deleteNote = (api: Api, id: string) =>
  unwrap(api.DELETE('/notes/{note_id}', { params: { path: { note_id: id } } }))

export const archiveNote = (api: Api, id: string) =>
  unwrap(api.POST('/notes/{note_id}/archive', { params: { path: { note_id: id } } }))

export const restoreNote = (api: Api, id: string) =>
  unwrap(api.POST('/notes/{note_id}/restore', { params: { path: { note_id: id } } }))

// A note write changes the note lists, the record pages' Notes tabs (all under
// ['notes']) and the contact timeline.
export const invalidateNotes = (queryClient: QueryClient) =>
  Promise.all([
    queryClient.invalidateQueries({ queryKey: ['notes'] }),
    queryClient.invalidateQueries({ queryKey: ['contacts', 'timeline'] }),
  ])

// The text after the first line, which is the title.
export const noteRest = (body: string) => body.slice(body.indexOf('\n') + 1 || body.length).trim()

// The web addresses in a note, for the links under its text. Punctuation that
// ends the sentence is not part of the address.
export function noteAddresses(body: string): string[] {
  const found = body.match(/\bhttps?:\/\/[^\s<>"]+/gi) ?? []
  return [...new Set(found.map(trimAddress))]
}

// Counts the brackets once: a long run of them must not be rescanned per
// character.
function trimAddress(url: string): string {
  const opened = url.split('(').length
  let closed = url.split(')').length
  let end = url.length
  while (end > 0) {
    const last = url[end - 1]
    // A closing bracket belongs to the address only if it opened one.
    if (last === ')' && closed > opened) closed -= 1
    else if (!".,;:!?'”’]}".includes(last)) break
    end -= 1
  }
  return url.slice(0, end)
}
