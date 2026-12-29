import { createFileRoute, redirect } from '@tanstack/react-router'

// The Inbox became Notes (#623): old bookmarks still arrive.
export const Route = createFileRoute('/_authed/inbox/')({
  beforeLoad: () => {
    throw redirect({ to: '/notes', replace: true })
  },
})
