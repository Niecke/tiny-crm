import { render, screen, within } from '@testing-library/react'
import { describe, expect, test, vi } from 'vitest'
import type { ProposalRead } from '../api/types'
import { ProposalCard } from './ProposalCard'

vi.mock('@tanstack/react-router', () => ({
  Link: ({ children }: { children: React.ReactNode }) => <a href="/">{children}</a>,
  useRouteContext: () => ({}),
}))

const notes = 'First paragraph with several words.\n\nSecond paragraph with more words.'

const update: ProposalRead = {
  id: 'p1',
  entity_type: 'organization',
  action: 'update',
  target_id: 'o1',
  entity_id: null,
  depends_on: [],
  proposed_payload: { notes: `${notes}\n\nAdded.`, city: 'Vienna' },
  reason: 'Refresh the notes',
  status: 'pending',
  created_at: '2026-11-21T10:00:00Z',
  source: 'agent',
  token_name: 'agent',
  target_label: 'andromeda Software GmbH',
  current: { version: 1, notes, city: 'Vienna' },
} as ProposalRead

describe('ProposalCard update diff', () => {
  test('gives the field column its own col and labels the value cells', () => {
    const { container } = render(
      <ul>
        <ProposalCard proposal={update} labels={{}} onApprove={() => {}} onReject={() => {}} />
      </ul>,
    )
    const table = container.querySelector('table.proposal-diff') as HTMLElement
    expect(table.querySelectorAll('colgroup > col')).toHaveLength(3)
    expect(table.querySelector('col.proposal-diff-field')).not.toBeNull()
    const cells = table.querySelectorAll('tbody td')
    expect(cells.length).toBeGreaterThan(0)
    cells.forEach((td, i) => expect(td.getAttribute('data-label')).toBe(i % 2 === 0 ? 'Current' : 'Proposed'))
  })

  test('marks only the rows that change', () => {
    render(
      <ul>
        <ProposalCard proposal={update} labels={{}} onApprove={() => {}} onReject={() => {}} />
      </ul>,
    )
    const notesRow = screen.getByRole('rowheader', { name: 'Notes' }).closest('tr') as HTMLElement
    const cityRow = screen.getByRole('rowheader', { name: 'City' }).closest('tr') as HTMLElement
    expect(notesRow).toHaveAttribute('data-changed')
    expect(cityRow).not.toHaveAttribute('data-changed')
    expect(within(notesRow).getAllByRole('cell')[1]).toHaveTextContent('Added.')
  })
})

describe('ProposalCard chains', () => {
  const child = {
    ...update,
    id: 'p2',
    entity_type: 'contact',
    action: 'create',
    target_id: null,
    entity_id: 'e2',
    depends_on: ['p1'],
    proposed_payload: { name: 'Maria', organization_id: 'e1' },
    current: null,
    target_label: null,
  } as ProposalRead

  test('names the pending record it builds on and what approving does', () => {
    render(
      <ul>
        <ProposalCard
          proposal={child}
          labels={{ e1: 'ACME (pending)' }}
          pendingIds={new Set(['e1'])}
          onApprove={() => {}} onReject={() => {}} />
      </ul>,
    )
    expect(screen.getByText(/Depends on: ACME \(pending\)/)).toBeInTheDocument()
    expect(screen.getByText('Also approves at least 1 pending proposal')).toBeInTheDocument()
  })

  test('says nothing about dependencies for a proposal that has none', () => {
    render(
      <ul>
        <ProposalCard proposal={update} labels={{}} onApprove={() => {}} onReject={() => {}} />
      </ul>,
    )
    expect(screen.queryByText(/Depends on/)).toBeNull()
    expect(screen.queryByText(/Also approves/)).toBeNull()
  })

  test('an invalid proposal shows its reason, not the buttons', () => {
    const invalid = { ...child, status: 'invalid', rejection_reason: 'Depends on a rejected proposal' } as ProposalRead
    render(
      <ul>
        <ProposalCard proposal={invalid} labels={{}} onApprove={() => {}} onReject={() => {}} />
      </ul>,
    )
    expect(screen.getByText('Invalid')).toBeInTheDocument()
    expect(screen.getByText(/Depends on a rejected proposal/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Approve' })).toBeNull()
  })
})

describe('ProposalCard lead candidate', () => {
  const lead = {
    ...update,
    id: 'p9',
    entity_type: 'lead_candidate',
    action: 'create',
    target_id: null,
    entity_id: 'l1',
    proposed_payload: {
      company_name: 'Foo GmbH',
      source: 'WKO',
      collected_on: '2026-12-01',
      source_url: 'https://wko.at/foo',
      verdict: 'not_a_fit',
      category: 'partner',
      entry_angle: 'Some **bold** claim',
    },
    current: null,
    target_label: null,
  } as ProposalRead

  test('shows every field with labels, a link and a rendered report', () => {
    render(
      <ul>
        <ProposalCard proposal={lead} labels={{}} onApprove={() => {}} onReject={() => {}} />
      </ul>,
    )
    expect(screen.getByText('New lead candidate')).toBeInTheDocument()
    expect(screen.getByText('Not a fit')).toBeInTheDocument()
    expect(screen.queryByText('not_a_fit')).toBeNull()
    expect(screen.getByText('Partner')).toBeInTheDocument()
    expect(screen.getByText('Collected')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'https://wko.at/foo' })).toHaveAttribute('href', 'https://wko.at/foo')
    expect(screen.getByText('bold').tagName).toBe('STRONG')
  })

  test('a javascript: source URL is never made a javascript: link', () => {
    const bad = { ...lead, proposed_payload: { ...lead.proposed_payload, source_url: 'javascript:alert(1)' } } as ProposalRead
    render(
      <ul>
        <ProposalCard proposal={bad} labels={{}} onApprove={() => {}} onReject={() => {}} />
      </ul>,
    )
    expect(screen.getByRole('link', { name: 'javascript:alert(1)' }).getAttribute('href')).not.toMatch(/^javascript:/)
  })

  test('an approved one links to the lead', () => {
    const approved = { ...lead, status: 'approved', target_id: 'l1' } as ProposalRead
    render(
      <ul>
        <ProposalCard proposal={approved} labels={{}} onApprove={() => {}} onReject={() => {}} />
      </ul>,
    )
    expect(screen.getByRole('link', { name: 'Open the lead' })).toBeInTheDocument()
  })
})

describe('ProposalCard provenance', () => {
  const card = (proposal: ProposalRead) =>
    render(
      <ul>
        <ProposalCard proposal={proposal} labels={{}} onApprove={() => {}} onReject={() => {}} />
      </ul>,
    )

  test('names AI research, which has no token', () => {
    card({ ...update, source: 'research', token_name: null })
    expect(screen.getByText('AI research')).toBeInTheDocument()
    expect(screen.queryByText('a deleted token')).not.toBeInTheDocument()
  })

  test('still names a deleted token for an agent', () => {
    card({ ...update, source: 'agent', token_name: null })
    expect(screen.getByText('a deleted token')).toBeInTheDocument()
  })
})

describe('ProposalCard sequence enrollment', () => {
  const proposal = {
    id: 'p9',
    entity_type: 'sequence_enrollment',
    action: 'create',
    target_id: null,
    entity_id: null,
    depends_on: [],
    proposed_payload: { sequence_template_id: 't1', deal_id: 'd1' },
    reason: 'Start the outreach',
    status: 'pending',
    created_at: '2026-12-01T10:00:00Z',
    source: 'agent',
    token_name: 'agent',
    target_label: null,
    current: null,
  } as ProposalRead

  test('names the sequence and the deal instead of their ids', () => {
    render(
      <ul>
        <ProposalCard
          proposal={proposal}
          labels={{ t1: 'Letter + LinkedIn', d1: 'Platform migration' }}
          onApprove={() => {}}
          onReject={() => {}}
        />
      </ul>,
    )
    expect(screen.getByText('New sequence')).toBeInTheDocument()
    expect(screen.getByText('Letter + LinkedIn')).toBeInTheDocument()
    expect(screen.getByText('Platform migration')).toBeInTheDocument()
  })

  test('once approved it links to the deal', () => {
    render(
      <ul>
        <ProposalCard
          proposal={{ ...proposal, status: 'approved', target_id: 'e1' } as ProposalRead}
          labels={{}}
          onApprove={() => {}}
          onReject={() => {}}
        />
      </ul>,
    )
    expect(screen.getByRole('link', { name: 'Open the deal' })).toBeInTheDocument()
  })
})

describe('ProposalCard profile', () => {
  const profile = {
    ...update,
    entity_type: 'profile',
    action: 'create',
    target_id: null,
    proposed_payload: { name: 'freelancermap', type: 'job_board', organization_id: 'o1' },
    current: null,
    target_label: null,
  } as ProposalRead
  const card = (proposal: ProposalRead) =>
    render(
      <ul>
        <ProposalCard proposal={proposal} labels={{ o1: 'ACME GmbH' }} onApprove={() => {}} onReject={() => {}} />
      </ul>,
    )

  test('words the type and names the company', () => {
    card(profile)
    expect(screen.getByText('Job board / project platform')).toBeInTheDocument()
    expect(screen.getByText('ACME GmbH')).toBeInTheDocument()
    expect(screen.queryByText('job_board')).toBeNull()
  })

  test('an approved one links to the profile', () => {
    card({ ...profile, status: 'approved', target_id: 'pr1' } as ProposalRead)
    expect(screen.getByRole('link', { name: 'Open the profile' })).toBeInTheDocument()
  })
})

describe('ProposalCard from a mail', () => {
  const fromMail = {
    ...update,
    source: 'mail-ai',
    token_name: null,
    interaction_id: 'i1',
    reason: 'They moved\n"we are in Graz now"',
  } as ProposalRead

  test.each(['pending', 'rejected'] as const)('names mail-ai and links the mail when %s', (state) => {
    render(
      <ul>
        <ProposalCard proposal={{ ...fromMail, status: state }} labels={{}} onApprove={() => {}} onReject={() => {}} />
      </ul>,
    )
    expect(screen.getByText('mail-ai')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Open the mail' })).toBeInTheDocument()
  })

  test('has no mail link on other proposals', () => {
    render(
      <ul>
        <ProposalCard proposal={update} labels={{}} onApprove={() => {}} onReject={() => {}} />
      </ul>,
    )
    expect(screen.queryByRole('link', { name: 'Open the mail' })).toBeNull()
  })
})
