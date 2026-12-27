import { act, renderHook } from '@testing-library/react'
import { afterEach, describe, expect, test, vi } from 'vitest'
import { matchPages, navPages, useCollapsedGroups } from './nav'

const labels = (text: string) => matchPages(text).map((p) => p.label)

describe('matchPages', () => {
  test('lists every page in sidebar order for no text', () => {
    expect(labels('  ')).toEqual(navPages.map((p) => p.label))
  })

  test('ignores case and surrounding space', () => {
    expect(labels(' LEADS ')).toEqual(['Leads'])
  })

  test('puts names that start with the text before those that only contain it', () => {
    // "Numbers" and "Contacts" come earlier in the sidebar than "Sequences".
    expect(labels('s').slice(0, 2)).toEqual(['Sequences', 'System'])
    expect(labels('co')).toEqual(['Contacts', 'Account'])
  })

  test('finds nothing for a text in no name', () => {
    expect(labels('zzz')).toEqual([])
  })
})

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
