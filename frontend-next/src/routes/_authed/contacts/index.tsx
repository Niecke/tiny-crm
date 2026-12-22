import { useQuery } from '@tanstack/react-query'
import { createFileRoute, Link } from '@tanstack/react-router'
import { useEffect, useState } from 'react'
import { Cell, Column, Row, Table, TableBody, TableHeader } from 'react-aria-components'
import { ArchivedToggle } from '../../../components/Archive'
import { ImportVCardDialog } from '../../../components/ImportVCardDialog'
import { KeepInTouchBulkDialog } from '../../../components/KeepInTouchBulkDialog'
import { TagFilter } from '../../../components/TagFilter'
import { Button } from '../../../components/ui/Button'
import { Pagination } from '../../../components/ui/Pagination'
import { SearchField } from '../../../components/ui/SearchField'
import { Select } from '../../../components/ui/Select'
import type { ContactRead } from '../../../api/types'
import {
  channelState,
  contactAttentionOptions,
  contactSortOptions,
  contactsQuery,
  exportAllContactsVcard,
  labelOf,
  lifecycleOptions,
  PAGE_SIZE,
  relationOptions,
} from '../../../contacts'
import { useDebounced } from '../../../useDebounced'
import { GOOGLE_DELETED_TAG } from '../../../googleSync'

export const Route = createFileRoute('/_authed/contacts/')({
  component: ContactsList,
})

function ContactsList() {
  const { api } = Route.useRouteContext()
  const filters = Route.useSearch()
  const { q = '', status, relation, tag: tags = [], sort, attention, archived = false, page = 1 } = filters
  const navigate = Route.useNavigate()

  const [input, setInput] = useState(q)
  const search = useDebounced(input.trim())

  // A new search or filter starts again at page one.
  useEffect(() => {
    if (search !== q)
      void navigate({ search: (prev) => ({ ...prev, q: search || undefined, page: undefined }), replace: true })
  }, [search, q, navigate])

  const { data, error, isPending, isPlaceholderData } = useQuery(
    contactsQuery(api, { q: search, status, relation, tags, sort, attention, archived, page }),
  )
  const [exportError, setExportError] = useState<string | null>(null)
  const [bulkOpen, setBulkOpen] = useState(false)
  const filtered = Boolean(search || status || relation || tags.length || attention)

  const handleExport = async () => {
    setExportError(null)
    try {
      await exportAllContactsVcard(api, archived)
    } catch (err: unknown) {
      setExportError(err instanceof Error ? err.message : 'Export failed')
    }
  }

  return (
    <div className="page">
      <header className="page-header page-header-row">
        <h1>Contacts</h1>
        <div className="header-actions">
          <Button variant="quiet" onPress={() => void handleExport()}>
            Export vCards
          </Button>
          <ImportVCardDialog api={api} />
          {/* Only for a tag filter on the live list: the bulk write reaches every live contact with these tags. */}
          {tags.length > 0 && !archived && (
            <>
              <Button variant="quiet" onPress={() => setBulkOpen(true)}>
                Keep in touch…
              </Button>
              {bulkOpen && <KeepInTouchBulkDialog api={api} tags={tags} isOpen onOpenChange={setBulkOpen} />}
            </>
          )}
          <Link to="/contacts/scan" search={filters} className="button button-quiet">
            Scan card
          </Link>
          <Link to="/contacts/new" search={filters} className="button">
            New contact
          </Link>
        </div>
      </header>

      {exportError && <p className="form-error">{exportError}</p>}

      <div className="toolbar filters">
        <SearchField label="Search contacts" placeholder="Search name or email" value={input} onChange={setInput} />
        <Select
          label="Status"
          hideLabel
          emptyLabel="Any status"
          options={lifecycleOptions}
          value={status ?? ''}
          onChange={(v) =>
            void navigate({ search: (prev) => ({ ...prev, status: v || undefined, page: undefined }), replace: true })
          }
        />
        <Select
          label="Relation"
          hideLabel
          emptyLabel="Any relation"
          options={relationOptions}
          value={relation ?? ''}
          onChange={(v) =>
            void navigate({ search: (prev) => ({ ...prev, relation: v || undefined, page: undefined }), replace: true })
          }
        />
        <Select
          label="Activity"
          hideLabel
          emptyLabel="Any activity"
          options={contactAttentionOptions}
          value={attention ?? ''}
          onChange={(v) =>
            void navigate({ search: (prev) => ({ ...prev, attention: v || undefined, page: undefined }), replace: true })
          }
        />
        <TagFilter
          archived={archived}
          value={tags}
          onChange={(v) =>
            void navigate({ search: (prev) => ({ ...prev, tag: v.length ? v : undefined, page: undefined }), replace: true })
          }
        />
        <Select
          label="Sort by"
          hideLabel
          options={contactSortOptions}
          value={sort ?? 'name'}
          onChange={(v) =>
            void navigate({
              search: (prev) => ({ ...prev, sort: v && v !== 'name' ? v : undefined, page: undefined }),
              replace: true,
            })
          }
        />
        <ArchivedToggle
          isSelected={archived}
          onChange={(v) =>
            void navigate({ search: (prev) => ({ ...prev, archived: v || undefined, tag: undefined, page: undefined }), replace: true })
          }
        />
      </div>

      {isPending ? (
        <p className="muted">Loading…</p>
      ) : error ? (
        <p className="form-error">{error.message}</p>
      ) : data.items.length === 0 && page === 1 ? (
        <p className="muted">
          {filtered ? 'No contact matches these filters.' : archived ? 'Nothing archived.' : 'No contacts yet.'}
        </p>
      ) : (
        <>
          <div className="panel table-wrap" data-stale={isPlaceholderData || undefined}>
            <Table
              aria-label="Contacts"
              className="table"
              onRowAction={(id) =>
                navigate({ to: '/contacts/$contactId', params: { contactId: String(id) }, search: filters })
              }
            >
              <TableHeader>
                <Column isRowHeader>Name</Column>
                <Column className="col-optional">Organization</Column>
                <Column>Status</Column>
              </TableHeader>
              <TableBody items={data.items}>
                {(c) => (
                  <Row id={c.id} className="table-row">
                    <Cell>
                      <span className="cell-main">
                        <span className="cell-title">{c.name}</span>
                        {(c.job_title || c.email) && <span className="cell-meta">{c.job_title || c.email}</span>}
                      </span>
                    </Cell>
                    <Cell className="col-optional muted">{c.organization_name}</Cell>
                    <Cell>
                      <span className="chips">
                        {c.lifecycle_status && <span className="badge">{labelOf(lifecycleOptions, c.lifecycle_status)}</span>}
                        <ChannelChip contact={c} />
                        {c.tags.includes(GOOGLE_DELETED_TAG) && (
                          <span className="badge" data-tone="warning" title="Deleted or unlabelled in Google — not synced until the tag is removed">
                            {GOOGLE_DELETED_TAG}
                          </span>
                        )}
                      </span>
                    </Cell>
                  </Row>
                )}
              </TableBody>
            </Table>
          </div>
          <Pagination
            page={page}
            pageSize={PAGE_SIZE}
            total={data.total}
            isStale={isPlaceholderData}
            onChange={(next) => void navigate({ search: (prev) => ({ ...prev, page: next > 1 ? next : undefined }) })}
          />
        </>
      )}
    </div>
  )
}

// May I write to them at all (#125): visible in the list, before a row is opened.
function ChannelChip({ contact }: { contact: ContactRead }) {
  const { label, tone } = channelState(contact)
  return (
    <span className="badge" data-tone={tone}>
      {label}
    </span>
  )
}
