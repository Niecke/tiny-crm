import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, type LinkProps, useLocation, useRouteContext, useRouter } from '@tanstack/react-router'
import { type ReactNode, useState } from 'react'
import { Dialog, Modal, ModalOverlay } from 'react-aria-components'
import { logout, meQuery } from '../auth'
import { releaseSession } from '../session'
import { captureCountQuery } from '../captures'
import { proposalCountQuery } from '../proposals'
import { retentionCountQuery } from '../retention'
import { dueCountQuery as dueTasksQuery } from '../tasks'
import { dueCountQuery } from '../watches'
import { GlobalSearch } from './GlobalSearch'
import { QuickCaptureButton } from './QuickCapture'
import { Button } from './ui/Button'

// Baked in by the Dockerfile; unset on the dev server, where the footer shows
// only the user.
const appVersion = import.meta.env.VITE_APP_VERSION

// Every screen of the app. Contacts and Tasks have entries of their own here;
// the Flutter app reached them only from other screens.
const nav: { label: string; to: LinkProps['to'] }[] = [
  { label: 'Dashboard', to: '/' },
  { label: 'Numbers', to: '/numbers' },
  { label: 'Inbox', to: '/inbox' },
  { label: 'Approvals', to: '/approvals' },
  { label: 'Data retention', to: '/retention' },
  { label: 'Leads', to: '/leads' },
  { label: 'Organizations', to: '/organizations' },
  { label: 'Contacts', to: '/contacts' },
  { label: 'Keep in touch', to: '/keep-in-touch' },
  { label: 'Tasks', to: '/tasks' },
  { label: 'Deals', to: '/deals' },
  { label: 'Sequences', to: '/sequences' },
  { label: 'Projects', to: '/projects' },
  { label: 'Interactions', to: '/interactions' },
  { label: 'Documents', to: '/documents' },
  { label: 'Watches', to: '/watches' },
  { label: 'Profiles', to: '/profiles' },
  { label: 'Account', to: '/account' },
  { label: 'System', to: '/system' },
]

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
  // The menu is open on the history entry it was opened on, and only there:
  // any navigation closes it — the back button too, which never goes through
  // a link in it, even back to an identical URL — without an effect to reset
  // it. Every entry has its own key; the href is the fallback.
  const entry = useLocation({ select: (l) => l.state.__TSR_key ?? l.href })
  const [openedOn, setOpenedOn] = useState<string | null>(null)
  const menuOpen = openedOn === entry
  const setMenuOpen = (open: boolean) => setOpenedOn(open ? entry : null)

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
        <NavLinks waiting={waiting} approvals={approvals} deletions={deletions} due={due} dueTasks={dueTasks} />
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
            <NavLinks
              waiting={waiting}
              approvals={approvals}
              deletions={deletions}
              due={due}
              dueTasks={dueTasks}
              onNavigate={() => setMenuOpen(false)}
            />
            <Account />
          </Dialog>
        </Modal>
      </ModalOverlay>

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

function NavLinks({
  waiting,
  approvals,
  deletions,
  due,
  dueTasks,
  onNavigate,
}: {
  waiting: number
  approvals: number
  deletions: number
  due: number
  dueTasks: number
  onNavigate?: () => void
}) {
  return (
    <nav className="nav" aria-label="Main">
      {nav.map((item) => (
        // Active matching is by prefix, so / needs to be exact or it would
        // stay highlighted on every page.
        <Link
          key={item.label}
          to={item.to}
          activeOptions={{ exact: item.to === '/' }}
          className="nav-link"
          // Also closes the menu when the link is the page already open,
          // which changes no pathname.
          onClick={onNavigate}
        >
          {item.label}
          {item.to === '/inbox' && waiting > 0 && (
            <span className="nav-count" aria-label={`${waiting} waiting`}>
              {waiting}
            </span>
          )}
          {item.to === '/approvals' && approvals > 0 && (
            <span className="nav-count" aria-label={`${approvals} pending`}>
              {approvals}
            </span>
          )}
          {item.to === '/retention' && deletions > 0 && (
            <span className="nav-count" aria-label={`${deletions} due for deletion`}>
              {deletions}
            </span>
          )}
          {item.to === '/tasks' && dueTasks > 0 && (
            <span className="nav-count" aria-label={`${dueTasks} due`}>
              {dueTasks}
            </span>
          )}
          {item.to === '/watches' && due > 0 && (
            <span className="nav-count" aria-label={`${due} due`}>
              {due}
            </span>
          )}
        </Link>
      ))}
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
