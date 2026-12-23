import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { clearCardUploads, dropUpload, keepUpload, moveUpload, useCardUploads } from './cardUploads'

let made = 0
const revoked = vi.fn()

beforeEach(() => {
  made = 0
  URL.createObjectURL = () => `blob:${++made}`
  URL.revokeObjectURL = revoked
})

afterEach(() => {
  clearCardUploads()
  revoked.mockClear()
})

const files = () => ({ front: new File(['f'], 'front.jpg'), back: new File(['b'], 'back.jpg') })
const sent = { front: new Blob(['f']), back: new Blob(['b']) }

test('keeps the other photos after the page is left and one scan is closed', () => {
  const first = renderHook(() => useCardUploads())
  act(() => {
    keepUpload('a', files(), sent)
    keepUpload('b', files(), sent)
  })
  act(() => dropUpload('a'))
  first.unmount()

  const { result } = renderHook(() => useCardUploads())
  expect(result.current.get('a')).toBeUndefined()
  expect(result.current.get('b')?.front.url).toBe('blob:3')
  expect(revoked.mock.calls).toEqual([['blob:1'], ['blob:2']])
})

test('a retried scan takes the photos along', () => {
  const { result } = renderHook(() => useCardUploads())
  act(() => keepUpload('a', files(), sent))
  const resent = { front: new Blob(['f2']), back: null }
  act(() => moveUpload('a', 'b', resent))

  expect(result.current.get('a')).toBeUndefined()
  expect(result.current.get('b')?.back?.url).toBe('blob:2')
  expect(result.current.get('b')?.sent).toBe(resent)
  expect(revoked).not.toHaveBeenCalled()
})

test('sign-out releases everything', () => {
  const { result } = renderHook(() => useCardUploads())
  act(() => keepUpload('a', files(), sent))
  act(() => clearCardUploads())

  expect(result.current.get('a')).toBeUndefined()
  expect(revoked).toHaveBeenCalledTimes(2)
})
