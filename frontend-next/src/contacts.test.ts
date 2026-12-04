import { describe, expect, test } from 'vitest'
import { channelState, firstContactBasisOptions, freelancerAnswer, labelOf, sourceOptions } from './contacts'

describe('labelOf', () => {
  test('labels a known value, passes an unknown one through, blanks a missing one', () => {
    expect(labelOf(sourceOptions, 'job_board')).toBe('Job board')
    expect(labelOf(sourceOptions, 'carrier_pigeon')).toBe('carrier_pigeon')
    expect(labelOf(sourceOptions, null)).toBe('')
  })
})

describe('freelancerAnswer', () => {
  test('three answers, and "never asked" stands out', () => {
    expect(freelancerAnswer(true)).toEqual({ label: 'Works with freelancers', tone: 'success' })
    expect(freelancerAnswer(false)).toEqual({ label: 'Does not use freelancers' })
    expect(freelancerAnswer(null)).toEqual({ label: 'Never asked about freelancers', tone: 'accent' })
    expect(freelancerAnswer(undefined)).toEqual(freelancerAnswer(null))
  })
})

describe('channelState', () => {
  const bases = firstContactBasisOptions.map((o) => o.value)

  test('do not contact overrides every basis', () => {
    for (const basis of bases) {
      expect(channelState({ first_contact_basis: basis, do_not_contact: true })).toEqual({
        emailAllowed: false,
        label: 'Do not contact',
        tone: 'danger',
        reason: 'Do not contact',
      })
    }
  })

  test('postal or in person only allows no email, and says why', () => {
    expect(channelState({ first_contact_basis: 'postal_or_in_person_only', do_not_contact: false })).toEqual({
      emailAllowed: false,
      label: 'Postal only',
      tone: 'warning',
      reason: 'No basis for unsolicited email — postal or in person only',
    })
  })

  test('every other basis allows email', () => {
    expect(channelState({ first_contact_basis: 'public_tender', do_not_contact: false })).toEqual({
      emailAllowed: true,
      label: 'Tender',
      tone: undefined,
      reason: null,
    })
    expect(channelState({ first_contact_basis: 'consent_given', do_not_contact: false })).toMatchObject({
      emailAllowed: true,
      label: 'Consent',
    })
    expect(channelState({ first_contact_basis: 'existing_relationship', do_not_contact: false })).toMatchObject({
      emailAllowed: true,
      label: 'Existing relationship',
    })
  })

  test('nothing recorded is no basis', () => {
    expect(channelState({}).emailAllowed).toBe(false)
    expect(channelState({ first_contact_basis: null, do_not_contact: null }).label).toBe('Postal only')
  })
})
