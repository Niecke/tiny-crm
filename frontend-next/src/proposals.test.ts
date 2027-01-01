import { describe, expect, test } from 'vitest'
import type { ProposalRead } from './api/types'
import { actionTitle, diffRows, fieldLabel, formatValue, shortUrl } from './proposals'

const proposal = (over: Partial<ProposalRead>): ProposalRead => ({
  id: 'p1',
  entity_type: 'contact',
  action: 'update',
  target_id: 'c1',
  entity_id: null,
  depends_on: [],
  proposed_payload: {},
  applied_payload: null,
  reason: 'why',
  field_sources: {},
  status: 'pending',
  rejection_reason: null,
  created_at: '2026-11-16T10:00:00Z',
  reviewed_at: null,
  source: 'agent',
  token_name: 'claude-code',
  current: null,
  target_label: null,
  ...over,
})

describe('fieldLabel', () => {
  test('words a key for a person', () => {
    expect(fieldLabel('contact', 'job_title')).toBe('Job title')
    expect(fieldLabel('contact', 'city')).toBe('City')
  })

  test('has its own wording for ids and dates', () => {
    expect(fieldLabel('contact', 'organization_id')).toBe('Organization')
    expect(fieldLabel('interaction', 'contact_ids')).toBe('Contacts')
    expect(fieldLabel('task', 'due_date')).toBe('Due')
  })
})

describe('formatValue', () => {
  const labels = { 'o-1': 'ACME GmbH', 'c-1': 'Maria' }

  test('blank values show a dash', () => {
    expect(formatValue(null)).toBe('—')
    expect(formatValue(undefined)).toBe('—')
    expect(formatValue('')).toBe('—')
    expect(formatValue([])).toBe('—')
  })

  test('booleans read as yes and no', () => {
    expect(formatValue(true)).toBe('Yes')
    expect(formatValue(false)).toBe('No')
  })

  test('ids become names, and arrays are joined', () => {
    expect(formatValue('o-1', labels)).toBe('ACME GmbH')
    expect(formatValue(['c-1', 'x-9'], labels)).toBe('Maria, x-9')
    expect(formatValue(['vip', 'lead'])).toBe('vip, lead')
  })

  test('numbers pass through', () => {
    expect(formatValue(40)).toBe('40')
    expect(formatValue(0)).toBe('0')
  })
})

describe('diffRows', () => {
  test('an update marks what changes and what does not', () => {
    const rows = diffRows(
      proposal({
        proposed_payload: { job_title: 'CTO', city: 'Wien', organization_id: 'o-1' },
        current: { job_title: 'Engineer', city: 'Wien', organization_id: null, version: 3 },
      }),
      { 'o-1': 'ACME GmbH' },
    )
    expect(rows).toEqual([
      { field: 'Job title', current: 'Engineer', proposed: 'CTO', changed: true },
      { field: 'City', current: 'Wien', proposed: 'Wien', changed: false },
      { field: 'Organization', current: '—', proposed: 'ACME GmbH', changed: true },
    ])
  })

  test('a create has nothing to compare against', () => {
    const rows = diffRows(
      proposal({ action: 'create', target_id: null, proposed_payload: { name: 'Maria', tags: ['vip'] } }),
    )
    expect(rows).toEqual([
      { field: 'Name', current: null, proposed: 'Maria', changed: true },
      { field: 'Tags', current: null, proposed: 'vip', changed: true },
    ])
  })

  test('shows what was applied once the reviewer edited it', () => {
    const rows = diffRows(
      proposal({ action: 'create', proposed_payload: { name: 'Maria Hubr' }, applied_payload: { name: 'Maria Huber' } }),
    )
    expect(rows[0].proposed).toBe('Maria Huber')
  })
})

describe('lead candidate fields', () => {
  test('are named the way the Leads pages name them', () => {
    expect(fieldLabel('lead_candidate', 'collected_on')).toBe('Collected')
    expect(fieldLabel('lead_candidate', 'source_url')).toBe('Source URL')
    expect(fieldLabel('lead_candidate', 'entry_angle')).toBe('Report')
  })
})

describe('project proposals', () => {
  test('are worded the way the project form words them', () => {
    expect(fieldLabel('project', 'start_date')).toBe('Start')
    expect(fieldLabel('project', 'end_date')).toBe('End')
    expect(fieldLabel('project', 'task_ids')).toBe('Tasks')
    expect(fieldLabel('project', 'document_ids')).toBe('Documents')
    expect(actionTitle({ action: 'create', entity_type: 'project' })).toBe('New project')
    expect(actionTitle({ action: 'archive', entity_type: 'project' })).toBe('Archive project')
  })
})

describe('profile proposals', () => {
  test('are worded the way the profile pages word them', () => {
    expect(fieldLabel('profile', 'profile_url')).toBe('Profile URL')
    expect(fieldLabel('profile', 'last_reviewed_on')).toBe('Last reviewed')
    expect(fieldLabel('profile', 'recurrence_rule')).toBe('Review')
    expect(fieldLabel('profile', 'recurrence_interval')).toBe('Review interval')
    expect(actionTitle({ action: 'create', entity_type: 'profile' })).toBe('New profile')
  })

  test('word type, status and cadence on both sides of an update', () => {
    const rows = diffRows(
      proposal({
        entity_type: 'profile',
        proposed_payload: { type: 'job_board', status: 'cv_submitted', recurrence_rule: 'yearly' },
        current: { type: 'agency', status: 'cv_submitted', recurrence_rule: 'monthly', version: 1 },
      }),
    )
    expect(rows.map((r) => [r.current, r.proposed, r.changed])).toEqual([
      ['Agency / recruiter', 'Job board / project platform', true],
      ['CV submitted', 'CV submitted', false],
      ['Monthly', 'Yearly', true],
    ])
  })

  test('leave the cadence of a task as it was', () => {
    expect(fieldLabel('task', 'recurrence_rule')).toBe('Recurrence rule')
  })
})

describe('actionTitle', () => {
  test('says what and to which kind of record', () => {
    expect(actionTitle({ action: 'create', entity_type: 'contact' })).toBe('New contact')
    expect(actionTitle({ action: 'update', entity_type: 'deal' })).toBe('Update deal')
    expect(actionTitle({ action: 'archive', entity_type: 'task' })).toBe('Archive task')
    expect(actionTitle({ action: 'create', entity_type: 'lead_candidate' })).toBe('New lead candidate')
  })
})

describe('approvals route', () => {
  test('accepts the invalid status as a filter', async () => {
    const { Route } = await import('./routes/_authed/approvals/index')
    const validate = Route.options.validateSearch as unknown as { parse: (s: unknown) => { status?: string } }
    expect(validate.parse({ status: 'invalid' }).status).toBe('invalid')
    expect(validate.parse({ status: 'bogus' }).status).toBeUndefined()
  })
})

describe('sources of researched values', () => {
  const source = { url: 'https://www.acp-gruppe.com/impressum', verified: true }
  const researched = {
    proposed_payload: { phone: '+43-1-89193-0', city: 'Wien' },
    field_sources: { phone: source },
  }

  test('come with their row, for an update and for a create', () => {
    for (const over of [
      { ...researched, current: { version: 1, phone: null, city: null } },
      { ...researched, action: 'create' as const },
    ]) {
      expect(diffRows(proposal(over)).map((row) => row.source)).toEqual([source, undefined])
    }
  })

  test('are not shown for a value the reviewer changed', () => {
    const rows = diffRows(
      proposal({ ...researched, applied_payload: { phone: '+43 1 1', city: 'Wien' } }),
    )
    expect(rows[0].source).toBeUndefined()
  })

  test('are shown for a value the reviewer kept', () => {
    const rows = diffRows(proposal({ ...researched, applied_payload: { ...researched.proposed_payload } }))
    expect(rows[0].source).toEqual(source)
  })

  test('a long address is cut, a short one loses only its scheme', () => {
    expect(shortUrl(source.url)).toBe('www.acp-gruppe.com/impressum')
    expect(shortUrl('https://acme.at/')).toBe('acme.at')
    expect(shortUrl(`https://acme.at/${'a'.repeat(80)}`)).toHaveLength(48)
  })
})
