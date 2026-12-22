import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { HttpResponse } from 'msw'
import { describe, expect, test } from 'vitest'
import { sequenceTemplate } from '../test/fixtures'
import { withQueryClient } from '../test/query'
import { http, server, testApi } from '../test/server'
import { SequenceTemplates } from './SequenceTemplates'

const page = <T,>(items: T[]) => ({ items, total: items.length, skip: 0, limit: 200 })

function renderList(templates = [sequenceTemplate()]) {
  server.use(http.get('/sequences/templates', () => HttpResponse.json(page(templates))))
  const { wrapper } = withQueryClient()
  render(<SequenceTemplates api={testApi()} />, { wrapper })
  return userEvent.setup()
}

describe('SequenceTemplates', () => {
  test('lists the sequences with their step count', async () => {
    renderList()

    expect(await screen.findByText('Letter + LinkedIn')).toBeInTheDocument()
    expect(screen.getByText(/2 steps/)).toBeInTheDocument()
  })

  test('says when there are none', async () => {
    renderList([])
    expect(await screen.findByText('No sequences yet.')).toBeInTheDocument()
  })

  test('creates a sequence from a name and a first step', async () => {
    const bodies: unknown[] = []
    server.use(
      http.post('/sequences/templates', async ({ request }) => {
        bodies.push(await request.json())
        return HttpResponse.json(sequenceTemplate(), { status: 201 })
      }),
    )
    const user = renderList([])

    await user.click(await screen.findByRole('button', { name: 'New sequence' }))
    await user.type(screen.getByRole('textbox', { name: 'Name' }), 'Cold outreach')
    await user.clear(screen.getByRole('textbox', { name: 'Task title (step 1)' }))
    await user.type(screen.getByRole('textbox', { name: 'Task title (step 1)' }), 'Write to {{contact}')
    await user.click(screen.getByRole('button', { name: /^(Save|Create)/ }))

    await waitFor(() => expect(bodies).toHaveLength(1))
    expect(bodies[0]).toMatchObject({
      name: 'Cold outreach',
      steps: [expect.objectContaining({ title: 'Write to {contact}', offset_days: 7 })],
    })
  })

  test('asks for a name and a task title before asking the server', async () => {
    let posted = 0
    server.use(
      http.post('/sequences/templates', () => {
        posted += 1
        return HttpResponse.json(sequenceTemplate(), { status: 201 })
      }),
    )
    const user = renderList([])

    await user.click(await screen.findByRole('button', { name: 'New sequence' }))
    await user.click(screen.getByRole('button', { name: /^(Save|Create)/ }))
    expect(await screen.findByText('Enter a name.')).toBeInTheDocument()

    await user.type(screen.getByRole('textbox', { name: 'Name' }), 'Bad')
    await user.clear(screen.getByRole('textbox', { name: 'Task title (step 1)' }))
    await user.click(screen.getByRole('button', { name: /^(Save|Create)/ }))
    expect(await screen.findByText('Step 1: enter a task title.')).toBeInTheDocument()
    expect(posted).toBe(0)
  })

  test("shows the server's refusal, for a placeholder it does not know", async () => {
    server.use(
      http.post('/sequences/templates', () =>
        HttpResponse.json({ detail: 'Unknown placeholder {nope}' } as never, { status: 422 }),
      ),
    )
    const user = renderList([])

    await user.click(await screen.findByRole('button', { name: 'New sequence' }))
    await user.type(screen.getByRole('textbox', { name: 'Name' }), 'Bad')
    await user.type(screen.getByRole('textbox', { name: 'Task title (step 1)' }), 'x')
    await user.click(screen.getByRole('button', { name: /^(Save|Create)/ }))

    expect(await screen.findByText(/Unknown placeholder/)).toBeInTheDocument()
  })
})
