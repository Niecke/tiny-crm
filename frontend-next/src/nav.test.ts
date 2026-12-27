import { act, renderHook } from '@testing-library/react'
import { afterEach, describe, expect, test, vi } from 'vitest'
import { useCollapsedGroups } from './nav'

const KEY = 'tinycrm.nav-collapsed'
const hook = () => renderHook(() => useCollapsedGroups()).result

afterEach(() => {
  vi.restoreAllMocks()
  localStorage.clear()
})

describe('useCollapsedGroups', () => {
  test('has nothing collapsed when nothing is stored', () => {
    expect(hook().current[0]).toEqual([])
  })

  test('remembers what is collapsed, and forgets what is expanded again', () => {
    const result = hook()
    act(() => result.current[1]('sales', true))
    expect(localStorage.getItem(KEY)).toBe('["sales"]')
    expect(hook().current[0]).toEqual(['sales'])

    act(() => result.current[1]('sales', false))
    expect(localStorage.getItem(KEY)).toBe('[]')
    expect(hook().current[0]).toEqual([])
  })

  test.each(['{not json', '{"sales":true}', '"sales"', 'null', '["gone"]'])('ignores %s', (stored) => {
    localStorage.setItem(KEY, stored)
    expect(hook().current[0]).toEqual([])
  })

  test('still collapses when storage is blocked', () => {
    const blocked = () => {
      throw new Error('blocked')
    }
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(blocked)
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(blocked)
    const result = hook()
    expect(result.current[0]).toEqual([])
    act(() => result.current[1]('admin', true))
    expect(result.current[0]).toEqual(['admin'])
  })
})
