import { describe, expect, test } from 'vitest'
import {
  canStartProject,
  dealValue,
  formatMoney,
  isDecided,
  lostCategoryOptions,
  moveDeal,
  probabilityFact,
  saveStageProbabilities,
  scopeOf,
  stageLabel,
  stageOptions,
  stageProbabilityBody,
  stageProbabilityValues,
  stageTone,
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
