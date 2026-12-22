import { describe, expect, test } from 'vitest'
import type { TaskSequenceRead } from './api/types'
import { endedLabel, sequenceNotice, stepLabel } from './sequences'

const base = { template_name: 'Letter + LinkedIn', status: 'active', next_task: null, deal_lost: false } as TaskSequenceRead

describe('sequenceNotice', () => {
  test('names the next step', () => {
    const notice = sequenceNotice({
      ...base,
      next_task: { title: 'Send LinkedIn request to Maria', due_date: '2026-12-31T22:59:00Z' } as TaskSequenceRead['next_task'],
    })
    expect(notice).toContain('Letter + LinkedIn: next step “Send LinkedIn request to Maria”')
  })

  test('says when the deal was lost at the end', () => {
    expect(sequenceNotice({ ...base, status: 'completed', deal_lost: true })).toContain('now lost (no response)')
  })

  test('says when a sequence has just run out, without a lost deal', () => {
    expect(sequenceNotice({ ...base, status: 'completed' })).toBe('Letter + LinkedIn has run out.')
  })

  test('says how it ended otherwise', () => {
    expect(sequenceNotice({ ...base, status: 'replied' })).toBe('Letter + LinkedIn ended: replied.')
  })
})

describe('labels', () => {
  test('step n of m, nothing once ended', () => {
    expect(stepLabel({ current_position: 2, step_count: 6 })).toBe('Step 2 of 6')
    expect(stepLabel({ current_position: null, step_count: 6 })).toBeNull()
  })

  test('how an ended sequence is described', () => {
    expect(endedLabel({ status: 'stopped', end_reason: 'manual' })).toBe('Stopped (by hand)')
    expect(endedLabel({ status: 'replied', end_reason: null })).toBe('Replied')
  })
})
