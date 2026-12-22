import { QueryClient } from '@tanstack/react-query'
import { describe, expect, test } from 'vitest'
import type { ProjectRead } from './api/types'
import { createProject, dealProjectsQuery, projectsQuery, statusOf, updateProject } from './projects'
import { http, server, testApi } from './test/server'

describe('statusOf', () => {
  const on = '2026-10-01'

  test.each([
    [{ start_date: '2026-01-01', end_date: '2026-09-30' }, 'completed'],
    [{ start_date: '2026-10-02', end_date: null }, 'upcoming'],
    [{ start_date: '2026-10-01', end_date: null }, 'active'],
    [{ start_date: '2026-01-01', end_date: '2026-10-01' }, 'active'],
  ])('%o is %s', (project, expected) => {
    expect(statusOf(project, on)).toBe(expected)
  })
})

describe('the deal that paid for a project (#119)', () => {
  const project = (overrides: Partial<ProjectRead> = {}): ProjectRead => ({
    id: 'project-1',
    name: 'Platform migration',
    description: null,
    start_date: '2026-10-01',
    end_date: null,
    deal_id: 'deal-1',
    contact_ids: [],
    task_ids: [],
    document_ids: [],
    created_at: '2026-10-01T08:00:00Z',
    updated_at: '2026-10-01T08:00:00Z',
    archived_at: null,
    version: 1,
    ...overrides,
  })

  test('a new project is sent with its deal', async () => {
    let sent: unknown
    server.use(
      http.post('/projects/', async ({ request, response }) => {
        sent = await request.json()
        return response(201).json(project())
      }),
    )

    await createProject(testApi(), {
      name: 'Platform migration',
      start_date: '2026-10-01',
      deal_id: 'deal-1',
      contact_ids: [],
      task_ids: [],
      document_ids: [],
    })

    expect(sent).toMatchObject({ deal_id: 'deal-1' })
  })

  test('unlinking sends the deal as null', async () => {
    let sent: unknown
    server.use(
      http.patch('/projects/{project_id}', async ({ request, response }) => {
        sent = await request.json()
        return response(200).json(project({ deal_id: null, version: 2 }))
      }),
    )

    await updateProject(testApi(), 'project-1', { deal_id: null }, 1)

    expect(sent).toEqual({ deal_id: null, version: 1 })
  })

  test("a deal's projects are listed by its id", async () => {
    let query: URLSearchParams | undefined
    server.use(
      http.get('/projects/', ({ request, response }) => {
        query = new URL(request.url).searchParams
        return response(200).json({ items: [project()], total: 1, skip: 0, limit: 50 })
      }),
    )

    const page = await new QueryClient().fetchQuery(dealProjectsQuery(testApi(), 'deal-1'))

    expect(query?.get('deal_id')).toBe('deal-1')
    expect(page.items.map((p) => p.id)).toEqual(['project-1'])
  })
})

describe('the quiet filter (#271)', () => {
  const asked = async (quiet?: boolean) => {
    let params: URLSearchParams | undefined
    server.use(
      http.get('/projects/', ({ request, response }) => {
        params = new URL(request.url).searchParams
        return response(200).json({ items: [], total: 0, skip: 0, limit: 25 })
      }),
    )
    await new QueryClient().fetchQuery(projectsQuery(testApi(), { quiet }))
    return params!
  }

  test('asks for quiet projects only when set', async () => {
    expect((await asked(true)).get('quiet')).toBe('true')
    expect((await asked()).has('quiet')).toBe(false)
  })
})
