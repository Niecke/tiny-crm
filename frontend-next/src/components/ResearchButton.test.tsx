import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, test, vi } from 'vitest'
import type { ResearchRun, ResearchSettingsRead } from '../api/types'
import { withQueryClient } from '../test/query'
import { http, server, testApi } from '../test/server'
import { ResearchButton, ResearchStatus } from './ResearchButton'

vi.mock('@tanstack/react-router', () => ({
  Link: ({ children, to }: { children: React.ReactNode; to: string }) => <a href={to}>{children}</a>,
  useRouteContext: () => ({ api: testApi() }),
}))

afterEach(() => vi.useRealTimers())

const settings: ResearchSettingsRead = {
  configured: true,
  api_base_url: 'https://llm.example.com/v1',
  model_name: 'm',
  has_api_key: true,
  search_provider: 'tavily',
  has_search_api_key: true,
}

const run = (status: ResearchRun['status'], extra: Partial<ResearchRun> = {}): ResearchRun => ({
  id: 'r1',
  target_type: 'organization',
  target_id: 'o1',
  focus: 'full',
  status,
  proposal_count: 0,
  pending_count: 0,
  error: null,
  created_at: '2026-12-22T10:00:00Z',
  finished_at: null,
  ...extra,
})

const latest = (...answers: (ResearchRun | null)[]) =>
  http.get('/research/runs/latest', ({ response }) =>
    response(200).json(answers.length > 1 ? (answers.shift() ?? null) : answers[0]),
  )

const show = (targetType: 'contact' | 'organization' = 'organization') => {
  const { wrapper, queryClient } = withQueryClient()
  render(
    <>
      <ResearchButton targetType={targetType} targetId="o1" />
      <ResearchStatus targetType={targetType} targetId="o1" />
    </>,
    { wrapper },
  )
  return queryClient
}

describe('ResearchButton', () => {
  test('starts a run with the chosen focus', async () => {
    const bodies: unknown[] = []
    server.use(
      latest(null),
      http.get('/research/settings', ({ response }) => response(200).json(settings)),
      http.post('/research/runs', async ({ request, response }) => {
        bodies.push(await request.json())
        return response(202).json(run('queued'))
      }),
    )
    show()

    await userEvent.click(screen.getByRole('button', { name: 'Research with AI' }))
    await userEvent.click(await screen.findByRole('radio', { name: 'Discover key executives' }))
    await userEvent.click(screen.getByRole('button', { name: 'Start research' }))

    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('AI research is queued…'))
    expect(bodies).toEqual([{ target_type: 'organization', target_id: 'o1', focus: 'executives' }])
    expect(screen.getByRole('button', { name: 'Research with AI' })).toBeDisabled()
  })

  test('offers no executives on a contact', async () => {
    server.use(latest(null), http.get('/research/settings', ({ response }) => response(200).json(settings)))
    show('contact')

    await userEvent.click(screen.getByRole('button', { name: 'Research with AI' }))

    expect(await screen.findByRole('radio', { name: 'Full profile audit' })).toBeChecked()
    expect(screen.queryByRole('radio', { name: 'Discover key executives' })).not.toBeInTheDocument()
  })

  test('links to the settings when there are none', async () => {
    server.use(
      latest(null),
      http.get('/research/settings', ({ response }) =>
        response(200).json({
          configured: true,
          has_api_key: false,
          search_provider: 'none',
          has_search_api_key: false,
        }),
      ),
    )
    show()

    await userEvent.click(screen.getByRole('button', { name: 'Research with AI' }))

    expect(await screen.findByRole('link', { name: 'Set up AI research' })).toHaveAttribute(
      'href',
      '/account/ai-research',
    )
    expect(screen.queryByRole('button', { name: 'Start research' })).not.toBeInTheDocument()
  })

  test('polls until the run is done, then refreshes the proposals', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    server.use(latest(run('running'), run('succeeded', { proposal_count: 2, pending_count: 2 })))
    const queryClient = show()
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')

    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('AI research is running…'))
    await vi.advanceTimersByTimeAsync(3000)

    await waitFor(() => expect(screen.getByRole('link', { name: '2 proposals to review' })).toBeInTheDocument())
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ['proposals'] })
  })

  test.each([
    [run('succeeded'), 'nothing new found.'],
    [run('succeeded', { proposal_count: 1 }), '1 proposal, none left to review.'],
    [run('failed', { error: 'The LLM provider refused the API key' }), 'refused the API key'],
  ])('says how a run ended', async (ended, text) => {
    server.use(latest(ended))
    show()

    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent(text))
  })
})
