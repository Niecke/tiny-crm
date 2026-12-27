import { useQuery } from '@tanstack/react-query'
import { useNavigate, useRouteContext } from '@tanstack/react-router'
import { type KeyboardEvent as ReactKeyboardEvent, type ReactNode, useEffect, useState } from 'react'
import {
  Autocomplete,
  Dialog,
  Header,
  Input,
  ListBox,
  ListBoxItem,
  ListBoxSection,
  Modal,
  ModalOverlay,
  TextField,
} from 'react-aria-components'
import type { SearchHit, SearchType } from '../api/types'
import { matchPages } from '../nav'
import { hitLink, hitMeta, isSearchable, searchQuery, typeLabels } from '../search'
import { useDebounced } from '../useDebounced'
import { useOpenOnEntry } from '../useOpenOnEntry'

// The record types the palette lists; the rest are a "See all results" away.
const RECORD_TYPES: SearchType[] = ['contacts', 'organizations', 'deals']
const SEE_ALL = 'see-all'
// Prefixed, so a page and a record cannot share a row id.
const pageKey = (to: string | undefined) => `page:${to}`
const hitKey = (hit: SearchHit) => `${hit.type}:${hit.id}`

// A field and the rows it finds: the sidebar's pages at once, then contacts,
// organizations and deals from the app-wide search. Used by the command palette
// and the phone menu. `children` are shown instead of the rows while nothing is
// typed.
//
// React Aria's Autocomplete keeps the focus in the field while the arrow keys
// move through the list, and highlights the first row as the text is typed.
// After a paste, a delete or an undo it highlights none; Enter then opens the
// first row all the same.
export function CommandSearch({
  onDone,
  autoFocus,
  children,
}: {
  onDone: () => void
  autoFocus?: boolean
  children?: ReactNode
}) {
  const { api } = useRouteContext({ from: '/_authed' })
  const navigate = useNavigate()
  const [input, setInput] = useState('')
  const text = input.trim()
  const q = useDebounced(text)
  const { data, error, isFetching, isPlaceholderData } = useQuery(searchQuery(api, q))

  // Only the answer to what is in the field now. The query keeps the previous
  // hits while the next ones load, and with the first row highlighted, Enter
  // would open a record found for an earlier text.
  const current = q === text && isSearchable(q)
  const found = current && !isPlaceholderData ? (data?.groups ?? []) : []
  const groups = found.filter((g) => RECORD_TYPES.includes(g.type) && g.items.length > 0)
  // Any type counts: the results page shows them all.
  const seeAll = found.some((g) => g.total > 0)
  const pages = matchPages(text)

  const loading = isSearchable(text) && (!current || isFetching)
  const failed = current && !loading ? error : null
  const empty = pages.length === 0 && groups.length === 0 && !seeAll

  function open(key: string | number) {
    const page = pages.find((p) => pageKey(p.to) === key)
    const hit = groups.flatMap((g) => g.items).find((h) => hitKey(h) === key)
    if (!page && !hit && key !== SEE_ALL) return
    onDone()
    if (page) void navigate({ to: page.to })
    else if (hit) void navigate(hitLink(hit))
    else void navigate({ to: '/search', search: { q: text } })
  }

  function onKeyDown(e: ReactKeyboardEvent<HTMLDivElement>) {
    if (e.key !== 'Enter' || e.nativeEvent.isComposing || !(e.target instanceof HTMLInputElement)) return
    const active = e.target.getAttribute('aria-activedescendant')
    if (active && document.getElementById(active)) return
    // The phone menu shows its nav, not rows, while nothing is typed.
    if (children && !text) return
    const first = pages[0] ? pageKey(pages[0].to) : groups[0] ? hitKey(groups[0].items[0]) : seeAll ? SEE_ALL : null
    if (first === null) return
    e.preventDefault()
    e.stopPropagation()
    open(first)
  }

  return (
    // Capture: Autocomplete stops the field's keydown events.
    <div className="command-search" onKeyDownCapture={onKeyDown}>
      <Autocomplete inputValue={input} onInputChange={setInput}>
        {/* Not ui/SearchField: its first Escape only clears the text, and the
            palette has to close on the first one. */}
        <TextField aria-label="Search pages and records" autoFocus={autoFocus}>
          <Input className="input" placeholder="Go to a page or record" />
        </TextField>
        {children && !text ? (
          children
        ) : (
          <>
            <ListBox className="listbox" aria-label="Results" onAction={open}>
              {pages.length > 0 && (
                <ListBoxSection id="pages" className="global-search-section">
                  <Header className="global-search-header">Pages</Header>
                  {pages.map((page) => (
                    <ListBoxItem key={page.to} id={pageKey(page.to)} textValue={page.label} className="listbox-item">
                      {page.label}
                    </ListBoxItem>
                  ))}
                </ListBoxSection>
              )}
              {groups.map((group) => (
                <ListBoxSection key={group.type} id={group.type} className="global-search-section">
                  <Header className="global-search-header">
                    {typeLabels[group.type]}
                    {group.total > group.items.length && <span className="muted"> · {group.total}</span>}
                  </Header>
                  {group.items.map((hit) => (
                    <ListBoxItem key={hitKey(hit)} id={hitKey(hit)} textValue={hit.title} className="listbox-item">
                      <span>{hit.title}</span>
                      {hitMeta(hit) && <span className="row-meta">{hitMeta(hit)}</span>}
                    </ListBoxItem>
                  ))}
                </ListBoxSection>
              ))}
              {seeAll && (
                <ListBoxItem id={SEE_ALL} textValue="See all results" className="listbox-item global-search-all">
                  See all results for “{text}”
                </ListBoxItem>
              )}
            </ListBox>
            {/* Below the list, not in its empty state: a matching page would
                hide that. */}
            {loading ? (
              <div className="listbox-empty">Searching…</div>
            ) : failed ? (
              <div className="listbox-empty global-search-error" role="alert">
                Search failed: {failed.message}
              </div>
            ) : (
              empty && <div className="listbox-empty">Nothing found.</div>
            )}
          </>
        )}
      </Autocomplete>
    </div>
  )
}

const isMac = () => /^(Mac|iP)/.test(navigator.platform)

// Ctrl+K, or Cmd+K on macOS, from anywhere in the app (#627). On macOS Ctrl+K
// is left alone: in a text field it deletes to the end of the line.
export function CommandPalette() {
  const [isOpen, setOpen] = useOpenOnEntry()

  useEffect(() => {
    function onKeyDown(e: KeyboardEvent) {
      const mac = isMac()
      const modifier = mac ? e.metaKey : e.ctrlKey
      const other = mac ? e.ctrlKey : e.metaKey
      if (e.key?.toLowerCase() !== 'k' || !modifier || other || e.altKey || e.shiftKey) return
      e.preventDefault()
      e.stopPropagation()
      if (e.repeat) return
      // Never over another dialog or the phone menu: navigating away from
      // under a half-filled form would lose its input.
      setOpen(!isOpen && !document.querySelector('.modal-overlay, .drawer-overlay'))
    }
    // Capture: Autocomplete stops keydown events, so one inside the palette
    // would never bubble up to here.
    document.addEventListener('keydown', onKeyDown, true)
    return () => document.removeEventListener('keydown', onKeyDown, true)
  }, [isOpen, setOpen])

  return (
    <ModalOverlay className="modal-overlay" isOpen={isOpen} onOpenChange={setOpen} isDismissable>
      <Modal className="modal palette">
        <Dialog className="palette-dialog" aria-label="Command palette">
          <CommandSearch autoFocus onDone={() => setOpen(false)} />
        </Dialog>
      </Modal>
    </ModalOverlay>
  )
}
