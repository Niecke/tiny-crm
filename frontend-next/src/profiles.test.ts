import { describe, expect, test } from 'vitest'
import { isOverdue, rateLabel, statusLabel, todayIso, typeLabel } from './profiles'
import { profile } from './test/fixtures'

describe('isOverdue', () => {
  test('overdue once the review day has passed', () => {
    expect(isOverdue(profile({ review_due_on: '2026-11-30' }), '2026-12-01')).toBe(true)
  })

  test('due today is not overdue yet', () => {
    expect(isOverdue(profile({ review_due_on: '2026-12-01' }), '2026-12-01')).toBe(false)
    expect(isOverdue(profile({ review_due_on: '2027-03-01' }), '2026-12-01')).toBe(false)
  })
})

describe('rateLabel', () => {
  test('a stated rate with its currency', () => {
    expect(rateLabel(profile({ day_rate: '850.00', currency: 'EUR' }))).toBe('850.00 EUR')
    expect(rateLabel(profile({ day_rate: '1200', currency: 'CHF' }))).toBe('1,200.00 CHF')
  })

  test('no rate stated', () => {
    expect(rateLabel(profile({ day_rate: null }))).toBeNull()
  })
})

describe('labels', () => {
  test('known values read as words, unknown ones as they are', () => {
    expect(typeLabel('partner_program')).toBe('Partner program')
    expect(statusLabel('cv_submitted')).toBe('CV submitted')
    expect(statusLabel('mystery')).toBe('mystery')
  })
})

describe('todayIso', () => {
  test('the local calendar day, zero-padded', () => {
    expect(todayIso(new Date(2026, 0, 5, 23, 30))).toBe('2026-01-05')
  })
})
