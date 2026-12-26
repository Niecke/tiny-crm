import { describe, expect, test } from 'vitest'
import { matchPages, navPages } from './nav'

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
