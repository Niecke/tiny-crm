import type { LinkProps } from '@tanstack/react-router'

// Every screen of the app, in sidebar order: the sidebar, the phone menu and
// the command palette all list from here. Contacts and Tasks have entries of
// their own; the Flutter app reached them only from other screens.
export const navPages: { label: string; to: LinkProps['to'] }[] = [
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

// The pages whose name contains the text, ignoring case: those that start with
// it first, otherwise in sidebar order. No text matches every page.
export function matchPages(text: string) {
  const query = text.trim().toLowerCase()
  const hits = navPages.filter((page) => page.label.toLowerCase().includes(query))
  const starts = (label: string) => Number(label.toLowerCase().startsWith(query))
  // Array sort is stable, so sidebar order holds within each half.
  return hits.sort((a, b) => starts(b.label) - starts(a.label))
}
