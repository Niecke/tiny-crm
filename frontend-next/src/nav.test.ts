import { act, renderHook } from '@testing-library/react'
import { afterEach, describe, expect, test, vi } from 'vitest'
import { groupOf, matchPages, navPages, useCollapsedGroups } from './nav'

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
// A page in Relationships, a group the cases below do not collapse.
const hook = () => renderHook(() => useCollapsedGroups('/contacts')).result
const hookOn = (pathname: string) =>
  renderHook((path: string) => useCollapsedGroups(path), { initialProps: pathname })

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

  test('shows the group of the current page open, without storing that', () => {
    localStorage.setItem(KEY, '["sales","admin"]')
    const write = vi.spyOn(Storage.prototype, 'setItem')
    expect(hookOn('/leads/5').result.current[0]).toEqual(['admin'])
    expect(write).not.toHaveBeenCalled()
    expect(localStorage.getItem(KEY)).toBe('["sales","admin"]')
  })

  test('collapses it again on a page of another group', () => {
    localStorage.setItem(KEY, '["sales"]')
    const { result, rerender } = hookOn('/leads')
    expect(result.current[0]).toEqual([])
    rerender('/')
    expect(result.current[0]).toEqual(['sales'])
  })

  test('closes the current group until the next page', () => {
    const { result, rerender } = hookOn('/leads')
    act(() => result.current[1]('sales', true))
    expect(result.current[0]).toEqual(['sales'])
    expect(localStorage.getItem(KEY)).toBe('["sales"]')
    rerender('/deals')
    expect(result.current[0]).toEqual([])
    expect(localStorage.getItem(KEY)).toBe('["sales"]')
  })

  test('keeps the current group stored as collapsed when another is toggled', () => {
    localStorage.setItem(KEY, '["sales"]')
    const { result } = hookOn('/leads')
    act(() => result.current[1]('admin', true))
    expect(result.current[0]).toEqual(['admin'])
    expect(localStorage.getItem(KEY)).toBe('["sales","admin"]')
  })
})

describe('groupOf', () => {
  test.each([
    ['/', 'today'],
    ['/leads/5', 'sales'],
    ['/account/sequences', 'admin'],
    ['/search', undefined],
    ['/leadsx', undefined],
  ])('puts %s in %s', (pathname, group) => {
    expect(groupOf(pathname)).toBe(group)
  })
})
