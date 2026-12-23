import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { HttpResponse } from 'msw'
import { describe, expect, test } from 'vitest'
import type { DocumentRead } from '../api/types'
import { documentQuery } from '../documents'
import { isSending } from '../paperless'
import { withQueryClient } from '../test/query'
import { http, server, testApi } from '../test/server'
import { PaperlessEraseWarning, PaperlessHandover } from './PaperlessHandover'

type Handover = NonNullable<DocumentRead['paperless']>

const handover = (overrides: Partial<Handover> = {}): Handover => ({
  status: 'done',
  error: null,
  outdated: false,
  sent_at: '2026-12-22T09:00:00Z',
  url: 'https://paperless.example.com/documents/77',
  ...overrides,
})

const document = (overrides: Partial<DocumentRead> = {}): DocumentRead => ({
  id: 'doc-1',
  title: 'Contract',
  description: null,
  tags: [],
  format: 'pdf',
  size: 10,
  storage_key: 'user/doc-1',
  has_preview: false,
  contact_ids: [],
  organization_ids: [],
  deal_ids: [],
  project_ids: [],
  created_at: '2026-12-01T08:00:00Z',
  updated_at: '2026-12-01T08:00:00Z',
  archived_at: null,
  version: 1,
  paperless: null,
  ...overrides,
})

// `answered` resolves once the component knows whether Paperless is set up.
function setup(doc: DocumentRead, configured = true) {
  server.use(http.get('/paperless/status', ({ response }) => response(200).json({ configured })))
  const api = testApi()
  const { queryClient, wrapper: Wrapper } = withQueryClient()
  const view = render(
    <Wrapper>
      <PaperlessHandover api={api} doc={doc} />
    </Wrapper>,
  )
  return {
    ...view,
    answered: () => waitFor(() => expect(queryClient.getQueryData(['paperless', 'status'])).toBeDefined()),
    cached: () => queryClient.getQueryData<DocumentRead>(documentQuery(api, doc.id).queryKey),
  }
}

const sendButton = () => screen.queryByRole('button', { name: /Send to Paperless|Try again/ })

describe('PaperlessHandover', () => {
  test('shows nothing where Paperless is not set up', async () => {
    const { container, answered } = setup(document(), false)

    await answered()

    expect(container).toBeEmptyDOMElement()
  })

  test('offers to send, says what that means, and takes the answer over', async () => {
    let calls = 0
    server.use(
      http.post('/documents/{document_id}/paperless', ({ response }) => {
        calls += 1
        return response(202).json(document({ paperless: handover({ status: 'queued', url: null }) }))
      }),
    )
    const { cached } = setup(document())

    await userEvent.click(await screen.findByRole('button', { name: 'Send to Paperless' }))

    await waitFor(() => expect(cached()?.paperless?.status).toBe('queued'))
    expect(calls).toBe(1)
    expect(screen.getByText(/may have an AI service classify it/)).toBeInTheDocument()
  })

  test.each(['queued', 'uploading', 'processing'] as const)('says it is sending while %s', async (status) => {
    const { answered } = setup(document({ paperless: handover({ status, url: null }) }))

    await answered()

    expect(screen.getByRole('status')).toHaveTextContent('Sending to Paperless…')
    expect(sendButton()).not.toBeInTheDocument()
    expect(isSending(handover({ status }))).toBe(true)
  })

  test('links to the document in Paperless once it is there', async () => {
    const { answered } = setup(document({ paperless: handover() }))

    await answered()

    const link = screen.getByRole('link', { name: 'In Paperless' })
    expect(link).toHaveAttribute('href', 'https://paperless.example.com/documents/77')
    expect(link).toHaveAttribute('target', '_blank')
    expect(screen.getByText('(VPN only)')).toBeInTheDocument()
    expect(sendButton()).not.toBeInTheDocument()
    expect(screen.queryByText(/was replaced since/)).not.toBeInTheDocument()
    expect(isSending(handover())).toBe(false)
  })

  test('says when Paperless has the older file', async () => {
    setup(document({ paperless: handover({ outdated: true }) }))

    expect(await screen.findByText('The file was replaced since. Paperless has the older one.')).toBeInTheDocument()
  })

  test('shows why it failed and offers to try again', async () => {
    const failed = handover({ status: 'failed', error: 'Paperless does not accept this file', url: null })
    server.use(
      http.post('/documents/{document_id}/paperless', ({ response }) =>
        response.untyped(HttpResponse.json({ detail: 'Could not queue the upload. Try again.' }, { status: 503 })),
      ),
    )
    setup(document({ paperless: failed }))

    expect(screen.getByText('Paperless does not accept this file')).toBeInTheDocument()
    await userEvent.click(await screen.findByRole('button', { name: 'Try again' }))

    expect(await screen.findByRole('alert')).toHaveTextContent('Could not queue the upload')
  })

  test('keeps the link but sends nothing for an archived document', async () => {
    const archived = '2026-12-20T08:00:00Z'
    const { answered } = setup(document({ archived_at: archived, paperless: handover() }))

    await answered()

    expect(screen.getByRole('link', { name: 'In Paperless' })).toBeInTheDocument()
    expect(sendButton()).not.toBeInTheDocument()
  })

  test('does not offer an archived document for sending', async () => {
    const { container, answered } = setup(document({ archived_at: '2026-12-20T08:00:00Z' }))

    await answered()

    expect(container).toBeEmptyDOMElement()
  })
})

describe('PaperlessEraseWarning', () => {
  test('warns about the copy, with the link where it is known', () => {
    render(<PaperlessEraseWarning handover={handover()} />)

    expect(screen.getByText(/A copy may exist in Paperless. Delete it there too./)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Open it in Paperless' })).toHaveAttribute('href', handover().url!)
  })

  test('warns without a link too, and says nothing without a handover', () => {
    const { container, rerender } = render(
      <PaperlessEraseWarning handover={handover({ status: 'failed', url: null })} />,
    )
    expect(container).toHaveTextContent('A copy may exist in Paperless')
    expect(screen.queryByRole('link')).not.toBeInTheDocument()

    rerender(<PaperlessEraseWarning handover={null} />)
    expect(container).toBeEmptyDOMElement()
  })
})
