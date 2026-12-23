import { QueryClient } from '@tanstack/react-query'
import { describe, expect, test } from 'vitest'
import {
  channelState,
  contactsQuery,
  findDuplicateContacts,
  firstContactBasisOptions,
  freelancerAnswer,
  labelOf,
  mergeContact,
  sourceOptions,
  worthCheckingForDuplicates,
} from './contacts'
import { contact } from './test/fixtures'
import { http, server, testApi } from './test/server'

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

describe('findDuplicateContacts', () => {
  test('asks with what was typed and leaves out what was not', async () => {
    let seen: URLSearchParams | undefined
    server.use(
      http.get('/contacts/duplicates', ({ request, response }) => {
        seen = new URL(request.url).searchParams
        return response(200).json([contact({ name: 'Ada Lovelace' })])
      }),
    )

    const found = await findDuplicateContacts(testApi(), { name: 'Ada', email: '', excludeId: 'contact-9' })

    expect(found.map((c) => c.name)).toEqual(['Ada Lovelace'])
    expect(Object.fromEntries(seen!)).toEqual({ name: 'Ada', exclude_id: 'contact-9' })
  })
})

describe('worthCheckingForDuplicates', () => {
  test('three letters of a name or an @ in the email', () => {
    expect(worthCheckingForDuplicates('Ad', '')).toBe(false)
    expect(worthCheckingForDuplicates(' Ad ', 'ada')).toBe(false)
    expect(worthCheckingForDuplicates('Ada', '')).toBe(true)
    expect(worthCheckingForDuplicates('', 'ada@')).toBe(true)
  })
})

describe('mergeContact', () => {
  test('posts the duplicate to the survivor and returns the survivor', async () => {
    let sent: unknown
    server.use(
      http.post('/contacts/{contact_id}/merge', async ({ params, request, response }) => {
        sent = { survivor: params.contact_id, body: await request.json() }
        return response(200).json(contact({ id: 'keep', name: 'Ada Lovelace' }))
      }),
    )

    const merged = await mergeContact(testApi(), 'keep', 'dup')

    expect(merged.id).toBe('keep')
    expect(sent).toEqual({ survivor: 'keep', body: { duplicate_id: 'dup' } })
  })
})

describe('contactsQuery', () => {
  const capture = () => {
    const seen: { params?: URLSearchParams } = {}
    server.use(
      http.get('/contacts/', ({ request, response }) => {
        seen.params = new URL(request.url).searchParams
        return response(200).json({ items: [], total: 0, skip: 0, limit: 25 })
      }),
    )
    return seen
  }

  test('sends every picked tag and the sort', async () => {
    const seen = capture()
    await new QueryClient().fetchQuery(contactsQuery(testApi(), { tags: ['vip', 'berlin'], sort: 'last_contact' }))
    expect(seen.params!.getAll('tag')).toEqual(['vip', 'berlin'])
    expect(seen.params!.get('sort')).toBe('last_contact')
  })

  test('leaves both out when nothing is picked', async () => {
    const seen = capture()
    await new QueryClient().fetchQuery(contactsQuery(testApi(), { tags: [] }))
    expect(seen.params!.has('tag')).toBe(false)
    expect(seen.params!.has('sort')).toBe(false)
  })

  test('the tags and the sort are part of the cache key', () => {
    const key = (f: Parameters<typeof contactsQuery>[1]) => JSON.stringify(contactsQuery(testApi(), f).queryKey)
    expect(key({ tags: ['vip'] })).not.toBe(key({}))
    expect(key({ sort: 'last_contact' })).not.toBe(key({}))
  })
})

describe('the attention filter (#271)', () => {
  test('is sent, and is part of the cache key', async () => {
    let params: URLSearchParams | undefined
    server.use(
      http.get('/contacts/', ({ request, response }) => {
        params = new URL(request.url).searchParams
        return response(200).json({ items: [], total: 0, skip: 0, limit: 25 })
      }),
    )

    await new QueryClient().fetchQuery(contactsQuery(testApi(), { attention: 'awaiting_reply' }))

    expect(params!.get('attention')).toBe('awaiting_reply')
    expect(contactsQuery(testApi(), { attention: 'untouched' }).queryKey).not.toEqual(contactsQuery(testApi(), {}).queryKey)
  })
})
