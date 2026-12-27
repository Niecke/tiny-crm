import type { LinkProps } from '@tanstack/react-router'
import { useState } from 'react'

// Every screen of the app, in the sidebar's groups. Contacts and Tasks have
// entries of their own here; the Flutter app reached them only from other
// screens.
export const navGroups: { id: string; label: string; items: { label: string; to: LinkProps['to'] }[] }[] = [
  {
    id: 'today',
    label: 'Today',
    items: [
      { label: 'Dashboard', to: '/' },
      { label: 'Tasks', to: '/tasks' },
      { label: 'Keep in touch', to: '/keep-in-touch' },
      { label: 'Approvals', to: '/approvals' },
      { label: 'Inbox', to: '/inbox' },
    ],
  },
  {
    id: 'sales',
    label: 'Sales',
    items: [
      { label: 'Leads', to: '/leads' },
      { label: 'Deals', to: '/deals' },
      { label: 'Sequences', to: '/sequences' },
      { label: 'Numbers', to: '/numbers' },
    ],
  },
  {
    id: 'relationships',
    label: 'Relationships',
    items: [
      { label: 'Organizations', to: '/organizations' },
      { label: 'Contacts', to: '/contacts' },
      { label: 'Interactions', to: '/interactions' },
      { label: 'Documents', to: '/documents' },
    ],
  },
  {
    id: 'business',
    label: 'Business',
    items: [
      { label: 'Projects', to: '/projects' },
      { label: 'Profiles & listings', to: '/profiles' },
      { label: 'Watches', to: '/watches' },
    ],
  },
  {
    id: 'admin',
    label: 'Admin',
    items: [
      { label: 'Data retention', to: '/retention' },
      { label: 'Account', to: '/account' },
      { label: 'System', to: '/system' },
    ],
  },
]

// Every page, in sidebar order: what the command palette lists.
export const navPages = navGroups.flatMap((group) => group.items)

// The pages whose name contains the text, ignoring case: those that start with
// it first, otherwise in sidebar order. No text matches every page.
export function matchPages(text: string) {
  const query = text.trim().toLowerCase()
  const hits = navPages.filter((page) => page.label.toLowerCase().includes(query))
  const starts = (label: string) => Number(label.toLowerCase().startsWith(query))
  // Array sort is stable, so sidebar order holds within each half.
  return hits.sort((a, b) => starts(b.label) - starts(a.label))
}

// The group of the page at this path, matched as the sidebar's links are: /
// exactly, every other entry by its path or anything below it.
export function groupOf(pathname: string): string | undefined {
  return navGroups.find((group) =>
    group.items.some(({ to }) => pathname === to || (to !== '/' && pathname.startsWith(`${to}/`))),
  )?.id
}

// The collapsed groups rather than the open ones, so a group added later
// starts expanded.
const STORAGE_KEY = 'tinycrm.nav-collapsed'

function read(): string[] {
  try {
    const stored: unknown = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? '[]')
    if (!Array.isArray(stored)) return []
    return navGroups.map((group) => group.id).filter((id) => stored.includes(id))
  } catch {
    // Storage blocked or not JSON: every group starts expanded.
    return []
  }
}

// Which sidebar groups to show collapsed. What the user collapses is remembered
// per browser; the group of the current page is shown open all the same, so the
// open page is never hidden after a load or a navigation.
export function useCollapsedGroups(pathname: string) {
  const [stored, setStored] = useState(read)
  // Closing the current group by hand holds for this page only.
  const [page, setPage] = useState({ pathname, closedHere: false })
  if (page.pathname !== pathname) setPage({ pathname, closedHere: false })
  const current = groupOf(pathname)
  const collapsed = page.closedHere ? stored : stored.filter((id) => id !== current)

  function setCollapsed(id: string, isCollapsed: boolean) {
    // From the stored list, not the shown one, so the current group being held
    // open does not forget that it was collapsed.
    const next = stored.filter((other) => other !== id)
    if (isCollapsed) next.push(id)
    setStored(next)
    if (id === current) setPage({ pathname, closedHere: isCollapsed })
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(next))
    } catch {
      // Storage blocked: it still collapses, a reload just forgets it.
    }
  }

  return [collapsed, setCollapsed] as const
}
