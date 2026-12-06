import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState } from 'react'
import { describe, expect, test, vi } from 'vitest'
import { withQueryClient } from '../test/query'
import { http, server, testApi } from '../test/server'
import { TagFilter } from './TagFilter'

vi.mock('@tanstack/react-router', () => ({ useRouteContext: () => ({ api: testApi() }) }))

function ControlledTagFilter({
  initialTags = [],
  onChange = () => {},
}: {
  initialTags?: string[]
  onChange?: (tags: string[]) => void
}) {
  const [tags, setTags] = useState<string[]>(initialTags)
  return (
    <TagFilter
      value={tags}
      onChange={(next) => {
        setTags(next)
        onChange(next)
      }}
    />
  )
}

describe('TagFilter', () => {
  test('offers the tags from GET /tags, without the ones already picked', async () => {
    server.use(http.get('/tags', ({ response }) => response(200).json(['vip', 'lead', 'client'])))
    const { wrapper } = withQueryClient()
    const user = userEvent.setup()

    render(<ControlledTagFilter initialTags={['vip']} />, { wrapper })
    await user.click(screen.getByRole('combobox', { name: 'Filter by tags' }))

    expect(await screen.findByRole('option', { name: 'lead' })).toBeInTheDocument()
    expect(screen.getByRole('option', { name: 'client' })).toBeInTheDocument()
    expect(screen.queryByRole('option', { name: 'vip' })).not.toBeInTheDocument()
  })

  test('picking a tag adds it to the filter and clears the input', async () => {
    server.use(http.get('/tags', ({ response }) => response(200).json(['lead', 'partner'])))
    const { wrapper } = withQueryClient()
    const user = userEvent.setup()
    const onChange = vi.fn()

    render(<ControlledTagFilter initialTags={['partner']} onChange={onChange} />, { wrapper })
    const combobox = screen.getByRole('combobox', { name: 'Filter by tags' })
    await user.click(combobox)
    await user.click(await screen.findByRole('option', { name: 'lead' }))

    expect(onChange).toHaveBeenCalledWith(['partner', 'lead'])
    // The list stays open for the next pick, so the chip is read as text.
    expect(await screen.findByText('lead')).toBeInTheDocument()
    expect(screen.queryByRole('option', { name: 'lead' })).not.toBeInTheDocument()
    expect(combobox).toHaveValue('')
  })

  test('a tag that does not exist cannot be added', async () => {
    server.use(http.get('/tags', ({ response }) => response(200).json(['frontend', 'freeze'])))
    const { wrapper } = withQueryClient()
    const user = userEvent.setup()
    const onChange = vi.fn()

    render(<ControlledTagFilter onChange={onChange} />, { wrapper })
    const combobox = screen.getByRole('combobox', { name: 'Filter by tags' })

    await user.type(combobox, 'free')
    expect(await screen.findByRole('option', { name: 'freeze' })).toBeInTheDocument()
    expect(screen.queryByRole('option', { name: 'frontend' })).not.toBeInTheDocument()
    expect(screen.queryByRole('option', { name: /Add/ })).not.toBeInTheDocument()

    await user.clear(combobox)
    await user.type(combobox, 'nonexistent{enter}')
    expect(await screen.findByText('No tag matches “nonexistent”.')).toBeInTheDocument()
    await user.type(combobox, ',')
    await user.tab()

    expect(onChange).not.toHaveBeenCalled()
    expect(screen.queryByRole('list', { name: 'Filtered by tags' })).not.toBeInTheDocument()
  })

  test('removing a chip calls onChange without it', async () => {
    server.use(http.get('/tags', ({ response }) => response(200).json(['vip', 'lead'])))
    const { wrapper } = withQueryClient()
    const user = userEvent.setup()
    const onChange = vi.fn()

    render(<ControlledTagFilter initialTags={['vip', 'lead']} onChange={onChange} />, { wrapper })
    await user.click(screen.getByRole('button', { name: 'Remove tag filter vip' }))

    expect(onChange).toHaveBeenCalledWith(['lead'])
    expect(screen.queryByRole('button', { name: 'Remove tag filter vip' })).not.toBeInTheDocument()
  })

  test('in the archive view it offers the tags of archived records', async () => {
    server.use(
      http.get('/tags', ({ query, response }) =>
        response(200).json(query.get('archived') === 'true' ? ['q3-campaign'] : ['vip']),
      ),
    )
    const { wrapper } = withQueryClient()
    const user = userEvent.setup()
    const onChange = vi.fn()

    render(<TagFilter archived value={[]} onChange={onChange} />, { wrapper })
    await user.click(screen.getByRole('combobox', { name: 'Filter by tags' }))
    await user.click(await screen.findByRole('option', { name: 'q3-campaign' }))

    expect(onChange).toHaveBeenCalledWith(['q3-campaign'])
    expect(screen.queryByRole('option', { name: 'vip' })).not.toBeInTheDocument()
  })
})
