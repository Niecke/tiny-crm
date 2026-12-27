import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, type LinkProps, useLocation, useRouteContext, useRouter } from '@tanstack/react-router'
import type { ReactNode } from 'react'
import {
  Button as AriaButton,
  Dialog,
  Disclosure,
  DisclosurePanel,
  Heading,
  Modal,
  ModalOverlay,
} from 'react-aria-components'
import { logout, meQuery } from '../auth'
import { releaseSession } from '../session'
import { captureCountQuery } from '../captures'
import { navGroups, useCollapsedGroups } from '../nav'
import { proposalCountQuery } from '../proposals'
import { retentionCountQuery } from '../retention'
import { dueCountQuery as dueTasksQuery } from '../tasks'
import { useOpenOnEntry } from '../useOpenOnEntry'
import { dueCountQuery } from '../watches'
import { CommandPalette, CommandSearch } from './CommandPalette'
import { GlobalSearch } from './GlobalSearch'
import { QuickCaptureButton } from './QuickCapture'
import { Button } from './ui/Button'

// Baked in by the Dockerfile; unset on the dev server, where the footer shows
// only the user.
const appVersion = import.meta.env.VITE_APP_VERSION

// A sidebar on a desktop. On a phone the sidebar is hidden and a slim top bar
// takes its place: the brand and a menu button that opens the same nav as a
// slide-in panel (styles.css, Narrow screens). The quick-note button is in the
// sidebar on a desktop and floats bottom right on a phone.
export function AppShell({ children }: { children: ReactNode }) {
  const { api } = useRouteContext({ from: '/_authed' })
  // Waiting captures, on the Inbox entry: the inbox is the one list nothing
  // else in the app would ever surface.
  const { data: inbox } = useQuery(captureCountQuery(api))
  const waiting = inbox?.new ?? 0
  // Changes an agent proposed, waiting for a yes or a no. Nothing else would
  // tell the operator they are there.
  // Asked again every minute: AI research adds to it from the background (#322).
  const { data: proposals } = useQuery({ ...proposalCountQuery(api), refetchInterval: 60_000 })
  const approvals = proposals?.pending ?? 0
  // Data due for deletion: nothing goes until it is approved, and only this
  // says it is waiting. The nightly job adds to it, so it is asked again too.
  const { data: retention } = useQuery({ ...retentionCountQuery(api), refetchInterval: 60_000 })
  const deletions = retention?.pending ?? 0
  // Sources due for a sweep, on the Watches entry, for the same reason: a
  // watch list nobody looks at is the failure it exists to prevent.
  const { data: due = 0 } = useQuery(dueCountQuery(api))
  // Open tasks due today or overdue, on the Tasks entry, like the watches.
  const { data: dueTasks = 0 } = useQuery(dueTasksQuery(api))
  const [menuOpen, setMenuOpen] = useOpenOnEntry()
  // Held here rather than in NavLinks: the sidebar stays mounted on a phone,
  // and it and the menu must not drift apart.
  const pathname = useLocation({ select: (l) => l.pathname })
  const [collapsed, setCollapsed] = useCollapsedGroups(pathname)
  // What is waiting, by the entry it is shown on. A collapsed group adds up
  // its own.
  const counts: Counts = {
    '/tasks': { count: dueTasks, label: `${dueTasks} due` },
    '/approvals': { count: approvals, label: `${approvals} pending` },
    '/inbox': { count: waiting, label: `${waiting} waiting` },
    '/watches': { count: due, label: `${due} due` },
    '/retention': { count: deletions, label: `${deletions} due for deletion` },
  }
  const navProps = { counts, collapsed, onCollapsedChange: setCollapsed }

  return (
    <div className="shell">
      <header className="topbar">
        <Link to="/" className="brand">
          tinyCRM
        </Link>
        <Button
          variant="quiet"
          className="menu-button"
          onPress={() => setMenuOpen(true)}
          aria-label={menuLabel(waiting, approvals, deletions)}
        >
          {waiting + approvals + deletions > 0 && (
            <span className="nav-count" aria-hidden="true">
              {waiting + approvals + deletions}
            </span>
          )}
          <span className="menu-icon" aria-hidden="true" />
        </Button>
      </header>

      <aside className="sidebar">
        <div className="brand">tinyCRM</div>
        <QuickCaptureButton className="quick-note-sidebar" />
        <NavLinks {...navProps} />
        <Account />
      </aside>

      {/* React Aria's modal: focus moves into the panel and stays there,
          Escape or a tap outside closes it, and focus returns to the button. */}
      <ModalOverlay className="drawer-overlay" isOpen={menuOpen} onOpenChange={setMenuOpen} isDismissable>
        <Modal className="drawer">
          <Dialog className="drawer-dialog" aria-label="Menu">
            <div className="drawer-head">
              <span className="brand">tinyCRM</span>
              <Button variant="quiet" className="drawer-close" onPress={() => setMenuOpen(false)} aria-label="Close menu">
                ×
              </Button>
            </div>
            {/* The phone's way into the command palette: typing swaps the
                nav for results. */}
            <CommandSearch onDone={() => setMenuOpen(false)}>
              <NavLinks {...navProps} onNavigate={() => setMenuOpen(false)} />
            </CommandSearch>
            <Account />
          </Dialog>
        </Modal>
      </ModalOverlay>

      <CommandPalette />

      <QuickCaptureButton className="quick-note-fab" />
      <main className="main">
        {/* Above every page, so finding something never starts with
            guessing which list it is in. */}
        <div className="appbar">
          <GlobalSearch />
        </div>
        {children}
      </main>
    </div>
  )
}

function menuLabel(waiting: number, approvals: number, deletions: number): string {
  const parts = [
    waiting > 0 && `${waiting} waiting in the inbox`,
    approvals > 0 && `${approvals} pending approval`,
    deletions > 0 && `${deletions} due for deletion`,
  ].filter(Boolean)
  return parts.length ? `Menu, ${parts.join(', ')}` : 'Menu'
}

type Counts = Partial<Record<NonNullable<LinkProps['to']>, { count: number; label: string }>>

function NavLinks({
  counts,
  collapsed,
  onCollapsedChange,
  onNavigate,
}: {
  counts: Counts
  collapsed: string[]
  onCollapsedChange: (id: string, collapsed: boolean) => void
  onNavigate?: () => void
}) {
  return (
    <nav className="nav" aria-label="Main">
      {navGroups.map((group) => {
        const isExpanded = !collapsed.includes(group.id)
        const sum = group.items.reduce((total, item) => total + (counts[item.to!]?.count ?? 0), 0)
        return (
          <Disclosure
            key={group.id}
            className={`nav-group nav-group-${group.id}`}
            isExpanded={isExpanded}
            onExpandedChange={(expanded) => onCollapsedChange(group.id, !expanded)}
          >
            <Heading level={2}>
              <AriaButton slot="trigger" className="nav-group-trigger">
                <span className="nav-group-label">{group.label}</span>
                {!isExpanded && sum > 0 && (
                  <span className="nav-count" aria-label={`${sum} open`}>
                    {sum}
                  </span>
                )}
                <svg className="nav-group-chevron" aria-hidden="true" viewBox="0 0 16 16">
                  <path d="M6 4l4 4-4 4" fill="none" stroke="currentColor" strokeWidth={2} />
                </svg>
              </AriaButton>
            </Heading>
            <DisclosurePanel>
              {/* The layout is on this wrapper: a `display` on the panel would
                  override the `hidden` attribute that closes it. */}
              <div className="nav-group-links">
                {group.items.map((item) => {
                  const badge = counts[item.to!]
                  return (
                    // Active matching is by prefix, so / needs to be exact or
                    // it would stay highlighted on every page.
                    <Link
                      key={item.label}
                      to={item.to}
                      activeOptions={{ exact: item.to === '/' }}
                      className="nav-link"
                      // Also closes the menu when the link is the page already
                      // open, which changes no pathname.
                      onClick={onNavigate}
                    >
                      {item.label}
                      {badge && badge.count > 0 && (
                        <span className="nav-count" aria-label={badge.label}>
                          {badge.count}
                        </span>
                      )}
                    </Link>
                  )
                })}
              </div>
            </DisclosurePanel>
          </Disclosure>
        )
      })}
    </nav>
  )
}

function Account() {
  const { api } = useRouteContext({ from: '/_authed' })
  const { data: me } = useQuery(meQuery(api))
  const queryClient = useQueryClient()
  const router = useRouter()

  // Ends the session server-side, then leaves. The cache goes last, after the
  // protected page has unmounted, so nothing refetches in between.
  async function signOut() {
    await logout(api)
    await router.navigate({ to: '/login' })
    releaseSession(queryClient)
  }

  return (
    <div className="sidebar-footer">
      <div className="sidebar-meta">
        <div className="sidebar-user" title={me?.email}>
          {me?.name ?? me?.email}
        </div>
        {appVersion && <div>{appVersion}</div>}
      </div>
      <Button variant="quiet" onPress={signOut}>
        Sign out
      </Button>
    </div>
  )
}
