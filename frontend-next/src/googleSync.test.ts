import { describe, expect, test } from 'vitest'
import { connectOutcome, reportCounts, reportSections, type SyncReport, tagTone } from './googleSync'

const empty: SyncReport = {
  dry_run: true,
  matches: [],
  ambiguous: [],
  create_in_google: [],
  create_in_crm: [],
  updated_in_crm: 0,
  updated_in_google: 0,
  unlinked: 0,
  deleted_in_google: 0,
  conflicts: 0,
}

describe('reportSections', () => {
  test('lists what the dry run found, section by section', () => {
    const report: SyncReport = {
      ...empty,
      matches: [
        { contact: { id: '1', name: 'Ada Lovelace' }, google: { resource_name: 'people/c1', name: 'Ada L.' }, matched_on: 'email' },
      ],
      ambiguous: [
        {
          contact: { id: '2', name: 'Carol' },
          candidates: [
            { resource_name: 'people/c2', name: 'Carol A' },
            { resource_name: 'people/c3', name: null },
          ],
        },
      ],
      create_in_google: [{ id: '3', name: 'Dave New' }],
      create_in_crm: [{ resource_name: 'people/c4', name: 'Eve' }],
    }

    expect(reportSections(report)).toEqual([
      { title: 'Matched', items: ['Ada Lovelace ↔ Ada L. (by email)'] },
      { title: 'Ambiguous — left alone until the duplicates are cleaned up', items: ['Carol ↔ Carol A, people/c3'] },
      { title: 'New in Google', items: ['Dave New'] },
      { title: 'New in tinyCRM', items: ['Eve'] },
    ])
  })

  test('leaves out empty sections', () => {
    expect(reportSections(empty)).toEqual([])
  })
})

describe('reportCounts', () => {
  test('names only what happens', () => {
    expect(reportCounts({ ...empty, updated_in_google: 1, unlinked: 2, conflicts: 3 })).toBe(
      '1 update to Google · 2 contacts tagged google-deleted · 3 conflicts',
    )
  })

  test('says so when there is nothing', () => {
    expect(reportCounts(empty)).toBe('Nothing else to change.')
  })
})

describe('connectOutcome', () => {
  test('reads the callback’s answer', () => {
    expect(connectOutcome('connected')?.tone).toBe('success')
    expect(connectOutcome('error')?.tone).toBe('danger')
    expect(connectOutcome('mail_denied')?.text).toMatch(/mail reading stays off/)
    expect(connectOutcome('send_denied')?.text).toMatch(/sending mail stays off/)
    expect(connectOutcome('other_account')?.text).toMatch(/different Google account/)
    expect(connectOutcome(undefined)).toBeNull()
  })
})

test('the google-deleted tag stands out', () => {
  expect(tagTone('google-deleted')).toBe('warning')
  expect(tagTone('vip')).toBeUndefined()
})
