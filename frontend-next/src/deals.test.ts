import { QueryClient } from '@tanstack/react-query'
import { describe, expect, test } from 'vitest'
import {
  daysUntil,
  deadlineDistance,
  canStartProject,
  dealValue,
  fitOptions,
  formatAmount,
  formatMoney,
  fromTriState,
  isDecided,
  lostCategoryOptions,
  moveDeal,
  optionLabel,
  probabilityFact,
  procedureOptions,
  saveStageProbabilities,
  dealsQuery,
  scopeOf,
  stageLabel,
  stageOptions,
  stageProbabilityBody,
  stageProbabilityValues,
  stageTone,
  tenderChip,
  toTriState,
  triStateLabel,
  valueSummary,
} from './deals'
import { deal } from './test/fixtures'
import { http, server, testApi } from './test/server'

describe('stages', () => {
  test('labels known stages and passes unknown ones through', () => {
    expect(stageLabel('negotiation')).toBe('Negotiation')
    expect(stageLabel('mystery')).toBe('mystery')
  })

  test('won, running, completed and lost are decided', () => {
    expect(['won', 'running', 'completed', 'lost'].every(isDecided)).toBe(true)
    expect(['draft', 'lead', 'qualified', 'proposal', 'negotiation'].some(isDecided)).toBe(false)
  })

  test('draft is the first stage of the pipeline', () => {
    expect(stageOptions[0]).toEqual({ value: 'draft', label: 'Draft' })
  })

  test('tones', () => {
    expect(stageTone('lost')).toBe('danger')
    expect(stageTone('running')).toBe('success')
    expect(stageTone('proposal')).toBe('accent')
    expect(stageTone('draft')).toBeUndefined()
  })
})

describe('scopeOf', () => {
  test('defaults to "On my plate"', () => {
    expect(scopeOf(undefined).value).toBe('plate')
    expect(scopeOf('nonsense').value).toBe('plate')
  })

  test('"On my plate" starts at draft and keeps won and running work on the board', () => {
    expect(scopeOf('plate').columns).toEqual(['draft', 'lead', 'qualified', 'proposal', 'negotiation', 'won', 'running'])
  })

  test('the attention scopes are deals in play with a flag, so no draft column', () => {
    const inPlay = ['lead', 'qualified', 'proposal', 'negotiation']
    expect(scopeOf('stalled')).toMatchObject({
      stalled: true,
      columns: inPlay,
    })
    expect(scopeOf('overdue')).toMatchObject({
      overdue: true,
      columns: inPlay,
    })
  })

  test('a draft has a stage scope of its own', () => {
    expect(scopeOf('stage-draft')).toMatchObject({
      stage: 'draft',
      columns: ['draft'],
    })
  })

  test('a single stage scope asks for that stage only', () => {
    expect(scopeOf('stage-lost')).toMatchObject({
      stage: 'lost',
      columns: ['lost'],
    })
  })
})

describe('formatMoney', () => {
  test.each([
    ['1234567.5', '1,234,567.50 EUR'],
    ['999', '999.00 EUR'],
    ['-1000', '-1,000.00 EUR'],
    ['0.1', '0.10 EUR'],
    // Never through a float: the API's precision is kept as sent.
    ['12.345', '12.345 EUR'],
    ['  42.00 ', '42.00 EUR'],
  ])('%s', (amount, expected) => {
    expect(formatMoney(amount, 'EUR')).toBe(expected)
  })

  test('shows what it cannot parse as it came', () => {
    expect(formatMoney('n/a', 'EUR')).toBe('n/a EUR')
  })
})

describe('formatAmount', () => {
  test('groups the thousands and keeps two decimals, with no currency', () => {
    expect(formatAmount('999999.9')).toBe('999,999.90')
    expect(formatAmount('n/a')).toBe('n/a')
  })
})

describe('dealValue', () => {
  test('a fixed price is its total', () => {
    expect(dealValue(deal({ fixed_value: '15000', expected_value: '15000' }))).toEqual({
      headline: '15,000.00 EUR',
      detail: null,
    })
  })

  test('a rate-based deal shows the total and how it was derived', () => {
    const d = deal({
      value_type: 'rate_based',
      rate: '100',
      rate_unit: 'hour',
      estimated_volume: '120',
      volume_unit: 'hour',
      expected_value: '12000',
    })
    expect(dealValue(d)).toEqual({
      headline: '12,000.00 EUR',
      detail: '100.00 EUR/hour × 120 hours',
    })
  })

  test('mismatched units show the rate and say why there is no total', () => {
    const d = deal({
      value_type: 'rate_based',
      rate: '800',
      rate_unit: 'day',
      estimated_volume: '3',
      volume_unit: 'month',
    })
    expect(dealValue(d)).toEqual({
      headline: '800.00 EUR/day',
      detail: 'Estimated in months at a day rate — no total derived',
    })
  })

  test('an open-ended retainer shows its rate and says so', () => {
    const d = deal({
      value_type: 'retainer',
      rate: '5000',
      rate_unit: 'month',
      is_open_ended: true,
    })
    expect(dealValue(d)).toEqual({
      headline: '5,000.00 EUR/month',
      detail: 'Open-ended — no total to forecast',
    })
    expect(valueSummary(d)).toBe('5,000.00 EUR/month · open-ended')
  })

  test('an unpriced deal has no value', () => {
    expect(dealValue(deal())).toEqual({ headline: null, detail: null })
    expect(valueSummary(deal({ is_open_ended: true }))).toBeNull()
  })
})

describe('public tenders', () => {
  // Local times, so the tests read the same in any timezone.
  const now = new Date(2026, 11, 4, 9, 0)
  const at = (day: number, hour = 10) => new Date(2026, 11, day, hour, 0).toISOString()

  test('days until counts calendar days, not 24-hour periods', () => {
    expect(daysUntil(at(4, 23), now)).toBe(0)
    expect(daysUntil(at(5, 0), now)).toBe(1)
    expect(daysUntil(at(3, 23), now)).toBe(-1)
  })

  test('the distance to a deadline reads as words', () => {
    expect(deadlineDistance(at(4, 12), now)).toBe('today')
    expect(deadlineDistance(at(4, 8), now)).toBe('closed today')
    expect(deadlineDistance(at(5), now)).toBe('tomorrow')
    expect(deadlineDistance(at(14), now)).toBe('in 10 days')
    expect(deadlineDistance(at(3), now)).toBe('closed yesterday')
    expect(deadlineDistance(at(1), now)).toBe('closed 3 days ago')
  })

  test('a direct deal has no tender chip', () => {
    expect(tenderChip(deal(), now)).toBeNull()
  })

  test('a tender chip says when it is due, and warns in the last three days', () => {
    expect(tenderChip(deal({ deal_kind: 'tender' }), now)).toEqual({ label: 'Tender' })
    const soon = tenderChip(deal({ deal_kind: 'tender', submission_deadline: at(7) }), now)
    expect(soon?.label).toMatch(/^Tender · due /)
    expect(soon?.tone).toBe('warning')
    expect(tenderChip(deal({ deal_kind: 'tender', submission_deadline: at(20) }), now)?.tone).toBeUndefined()
    expect(tenderChip(deal({ deal_kind: 'tender', submission_deadline: at(1) }), now)?.tone).toBeUndefined()
  })

  test('unknown is its own answer, not "no"', () => {
    expect(toTriState(null)).toBe('')
    expect(toTriState(false)).toBe('no')
    expect(toTriState(true)).toBe('yes')
    expect(fromTriState('')).toBeNull()
    expect(fromTriState('no')).toBe(false)
    expect(fromTriState('yes')).toBe(true)
    expect(triStateLabel(null)).toBe('Unknown')
    expect(triStateLabel(false)).toBe('No')
  })

  test('option labels', () => {
    expect(optionLabel(procedureOptions, 'framework_call_off')).toBe('Framework call-off')
    expect(optionLabel(fitOptions, 'consortium_only')).toBe('Consortium only')
    expect(optionLabel(fitOptions, null)).toBeNull()
  })
})

describe('canStartProject (#119)', () => {
  test('a won or running deal offers to start its project', () => {
    expect(canStartProject(deal({ stage: 'won' }))).toBe(true)
    expect(canStartProject(deal({ stage: 'running' }))).toBe(true)
  })

  test('a deal not yet won, finished or lost does not', () => {
    for (const stage of ['draft', 'lead', 'proposal', 'completed', 'lost'] as const) {
      expect(canStartProject(deal({ stage }))).toBe(false)
    }
  })

  test('an archived deal does not', () => {
    expect(canStartProject(deal({ stage: 'won', archived_at: '2026-10-01T08:00:00Z' }))).toBe(false)
  })
})

describe('moveDeal', () => {
  function recordStageBodies() {
    const bodies: unknown[] = []
    server.use(
      http.post('/deals/{deal_id}/stage', async ({ request, params, response }) => {
        const body = await request.json()
        bodies.push(body)
        return response(200).json(deal({ id: params.deal_id, stage: body.stage }))
      }),
    )
    return bodies
  }

  test('sends the reason, category and revisit date with a move to Lost', async () => {
    const bodies = recordStageBodies()

    await moveDeal(testApi(), 'deal-1', 'lost', {
      reason: 'Too dear',
      category: 'price',
      revisitAt: '2027-03-01',
    })

    expect(bodies).toEqual([
      {
        stage: 'lost',
        lost_reason: 'Too dear',
        lost_category: 'price',
        revisit_at: '2027-03-01',
      },
    ])
  })

  test('sends none of them with any other move, which the API would refuse', async () => {
    const bodies = recordStageBodies()

    await moveDeal(testApi(), 'deal-1', 'won', {
      reason: 'Too dear',
      category: 'price',
      revisitAt: '2027-03-01',
    })

    expect(bodies).toEqual([{ stage: 'won', lost_reason: null }])
  })

  test('sends the tasks to complete, and no field when there are none', async () => {
    const bodies = recordStageBodies()

    await moveDeal(testApi(), 'deal-1', 'won', {}, ['task-1', 'task-2'])
    await moveDeal(testApi(), 'deal-1', 'won', {}, [])

    expect(bodies).toEqual([
      { stage: 'won', lost_reason: null, complete_task_ids: ['task-1', 'task-2'] },
      { stage: 'won', lost_reason: null },
    ])
  })

  test('the lost categories are the closed set the API accepts', () => {
    expect(lostCategoryOptions.map((o) => o.value)).toEqual(['price', 'timing', 'scope', 'competitor', 'no_response', 'other'])
  })
})

describe('probabilityFact', () => {
  test('marks a stage default as such', () => {
    expect(probabilityFact(deal({ effective_probability: 25, probability_source: 'stage_default' }))).toEqual({
      value: '25%',
      stageDefault: true,
    })
  })

  test('a typed probability is shown plain', () => {
    expect(probabilityFact(deal({ probability: 40, effective_probability: 40, probability_source: 'typed' }))).toEqual({
      value: '40%',
      stageDefault: false,
    })
  })

  test('a draft has none', () => {
    expect(probabilityFact(deal({ stage: 'draft', effective_probability: null, probability_source: null }))).toBeNull()
  })
})

describe('stage probabilities', () => {
  const rows = [
    { stage: 'lead', probability: 10, is_default: true, repo_default: 10 },
    { stage: 'qualified', probability: 30, is_default: false, repo_default: 25 },
    { stage: 'proposal', probability: 50, is_default: true, repo_default: 50 },
    { stage: 'negotiation', probability: 75, is_default: true, repo_default: 75 },
  ] as const

  test('the form starts from the saved values', () => {
    expect(stageProbabilityValues([...rows])).toEqual({ lead: '10', qualified: '30', proposal: '50', negotiation: '75' })
  })

  test('saving submits all four stages in pipeline order', async () => {
    const bodies: unknown[] = []
    server.use(
      http.put('/deals/stage-probabilities', async ({ request, response }) => {
        bodies.push(await request.json())
        return response(200).json([...rows])
      }),
    )

    const body = stageProbabilityBody({ negotiation: '80', proposal: '55', qualified: '30', lead: '5' })
    await saveStageProbabilities(testApi(), body)

    expect(bodies).toEqual([
      [
        { stage: 'lead', probability: 5 },
        { stage: 'qualified', probability: 30 },
        { stage: 'proposal', probability: 55 },
        { stage: 'negotiation', probability: 80 },
      ],
    ])
  })
})

describe('the revisit scope (#271)', () => {
  test('asks for the lost deals that are due', async () => {
    let params: URLSearchParams | undefined
    server.use(
      http.get('/deals/', ({ request, response }) => {
        params = new URL(request.url).searchParams
        return response(200).json({ items: [], total: 0, skip: 0, limit: 25 })
      }),
    )

    await new QueryClient().fetchQuery(dealsQuery(testApi(), { scope: 'revisit' }))

    expect(params!.get('revisit')).toBe('true')
    expect(params!.has('status')).toBe(false)
    expect(scopeOf('revisit').columns).toEqual(['lost'])
  })
})
