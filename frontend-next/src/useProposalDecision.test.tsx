import { act, renderHook, waitFor } from '@testing-library/react'
import { HttpResponse } from 'msw'
import { describe, expect, test, vi } from 'vitest'
import { ApiError } from './api/client'
import type { ProposalRead } from './api/types'
import { withQueryClient } from './test/query'
import { http, server, testApi } from './test/server'
import { decisionMessage, useProposalDecision } from './useProposalDecision'

const proposal: ProposalRead = {
  id: 'p1',
  entity_type: 'task',
  action: 'create',
  target_id: null,
  entity_id: 'e1',
  depends_on: [],
  field_sources: {},
  proposed_payload: { title: 'Call back', contact_id: 'c1' },
  applied_payload: null,
  reason: 'why',
  status: 'pending',
  rejection_reason: null,
  created_at: '2026-11-16T10:00:00Z',
  reviewed_at: null,
  source: 'agent',
  token_name: 'claude-code',
  current: null,
  target_label: null,
}

describe('decisionMessage', () => {
  test('words each error of a 422 list as field and message', () => {
    const error = new ApiError(
      422,
      [
        { type: 'int_parsing', loc: ['payload', 'priority'], msg: 'Input should be a valid integer' },
        { type: 'extra_forbidden', loc: ['payload', 'colour'], msg: 'Extra inputs are not permitted' },
      ],
      '/api/proposals/p1/approve → 422',
    )
    expect(decisionMessage(error)).toBe(
      'priority: Input should be a valid integer; colour: Extra inputs are not permitted',
    )
  })

  test('an error on the whole payload has no field', () => {
    const error = new ApiError(
      422,
      [{ type: 'missing_link', loc: ['payload'], msg: 'A task proposal needs at least one of contact_id' }],
      'x → 422',
    )
    expect(decisionMessage(error)).toBe('A task proposal needs at least one of contact_id')
  })

  test('a string detail keeps its message', () => {
    expect(decisionMessage(new ApiError(409, 'Proposal is not pending', 'Proposal is not pending'))).toBe(
      'Proposal is not pending',
    )
  })
})

describe('useProposalDecision', () => {
  test('approving one that builds on others refetches the whole inbox', async () => {
    server.use(
      http.post('/proposals/{proposal_id}/approve', ({ response }) =>
        response.untyped(HttpResponse.json({ ...proposal, status: 'approved', depends_on: ['p0'] })),
      ),
    )
    const { wrapper, queryClient } = withQueryClient()
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    const { result } = renderHook(() => useProposalDecision(testApi()), { wrapper })

    act(() => result.current.approve({ ...proposal, depends_on: ['p0'] }))

    await waitFor(() => expect(invalidate).toHaveBeenCalledWith({ queryKey: ['proposals'] }))
    // A parent can be of any type: organizations too, for a task.
    await waitFor(() => expect(invalidate).toHaveBeenCalledWith({ queryKey: ['organizations'] }))
  })

  test('approving a lead candidate refreshes the leads', async () => {
    server.use(
      http.post('/proposals/{proposal_id}/approve', ({ response }) =>
        response.untyped(HttpResponse.json({ ...proposal, entity_type: 'lead_candidate', status: 'approved' })),
      ),
    )
    const { wrapper, queryClient } = withQueryClient()
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    const { result } = renderHook(() => useProposalDecision(testApi()), { wrapper })

    act(() => result.current.approve({ ...proposal, entity_type: 'lead_candidate' }))

    await waitFor(() => expect(invalidate).toHaveBeenCalledWith({ queryKey: ['leads'] }))
  })

  test('approving a profile refreshes the profiles and their review tasks', async () => {
    server.use(
      http.post('/proposals/{proposal_id}/approve', ({ response }) =>
        response.untyped(HttpResponse.json({ ...proposal, entity_type: 'profile', status: 'approved' })),
      ),
    )
    const { wrapper, queryClient } = withQueryClient()
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    const { result } = renderHook(() => useProposalDecision(testApi()), { wrapper })

    act(() => result.current.approve({ ...proposal, entity_type: 'profile' }))

    await waitFor(() => expect(invalidate).toHaveBeenCalledWith({ queryKey: ['profiles'] }))
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ['tasks'] })
  })

  test('approving a project refreshes the projects and the tasks it links', async () => {
    server.use(
      http.post('/proposals/{proposal_id}/approve', ({ response }) =>
        response.untyped(HttpResponse.json({ ...proposal, entity_type: 'project', status: 'approved' })),
      ),
    )
    const { wrapper, queryClient } = withQueryClient()
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    const { result } = renderHook(() => useProposalDecision(testApi()), { wrapper })

    act(() => result.current.approve({ ...proposal, entity_type: 'project' }))

    await waitFor(() => expect(invalidate).toHaveBeenCalledWith({ queryKey: ['projects'] }))
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ['tasks'] })
  })

  test('a refused approval shows what the backend said', async () => {
    server.use(
      http.post('/proposals/{proposal_id}/approve', ({ response }) =>
        response.untyped(
          HttpResponse.json(
            {
              detail: [
                {
                  type: 'missing_link',
                  loc: ['payload'],
                  msg: 'A task proposal needs at least one of contact_id, deal_id, interaction_id',
                  input: null,
                },
              ],
            },
            { status: 422 },
          ),
        ),
      ),
    )
    const { wrapper } = withQueryClient()
    const { result } = renderHook(() => useProposalDecision(testApi()), { wrapper })

    act(() => result.current.approve(proposal, { payload: { title: 'Call back' } }))

    await waitFor(() =>
      expect(result.current.errors.p1).toBe(
        'A task proposal needs at least one of contact_id, deal_id, interaction_id',
      ),
    )
  })
})
