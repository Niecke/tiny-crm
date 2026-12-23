import { queryOptions } from '@tanstack/react-query'
import type { FieldValues, Path, UseFormSetError } from 'react-hook-form'
import { z } from 'zod'
import { type Api, ApiError, unwrap } from './api/client'
import type { CompanySettingsUpdate, UserLetterSenderUpdate } from './api/types'

// Who the letters are from (#591): the company, and the signed-in user's own
// signature. Both GETs answer null until something is saved.
export const companySettingsQuery = (api: Api) =>
  queryOptions({
    queryKey: ['company-settings'],
    queryFn: () => unwrap(api.GET('/admin/company')),
  })

export const saveCompanySettings = (api: Api, body: CompanySettingsUpdate) =>
  unwrap(api.PUT('/admin/company', { body }))

export const letterSenderQuery = (api: Api) =>
  queryOptions({
    queryKey: ['letter-sender'],
    queryFn: () => unwrap(api.GET('/users/me/letter-sender')),
  })

export const saveLetterSender = (api: Api, body: UserLetterSenderUpdate) =>
  unwrap(api.PUT('/users/me/letter-sender', { body }))

// The limits of backend/app/schemas/letter_sender.py.
export const requiredLine = z.string().trim().min(1, 'Required.').max(300, 'At most 300 characters.')

const isHttp = (value: string) => value === '' || /^https?:\/\//.test(value)
const HTTP_MESSAGE = 'Must start with http:// or https://.'

export const requiredUrl = requiredLine.refine(isHttp, HTTP_MESSAGE)
export const optionalLine = z.string().trim().max(300, 'At most 300 characters.')
// The privacy notice prints its link as `<url>`, which allows none of these.
export const optionalUrl = optionalLine
  .refine(isHttp, HTTP_MESSAGE)
  .refine((value) => !/[\s<>]/.test(value), 'Must not contain spaces, < or >.')
export const notice = z.string().trim().max(2_000, 'At most 2000 characters.')

// Puts the API's 422 on the fields it names. False if there was nothing to put
// anywhere: then the caller shows the error's own message.
export function showFieldErrors<T extends FieldValues>(error: unknown, setError: UseFormSetError<T>): boolean {
  if (!(error instanceof ApiError) || !Array.isArray(error.detail)) return false
  const items = error.detail as { loc?: unknown[]; msg?: string }[]
  let shown = false
  for (const { loc, msg } of items) {
    const field = loc?.[1]
    if (typeof field !== 'string') continue
    setError(field as Path<T>, { message: msg?.replace(/^Value error, /, '') })
    shown = true
  }
  return shown
}
