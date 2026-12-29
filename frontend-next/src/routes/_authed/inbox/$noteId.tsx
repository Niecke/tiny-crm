import { createFileRoute, redirect } from '@tanstack/react-router'

// A note kept the id of the inbox entry it was (#623).
export const Route = createFileRoute('/_authed/inbox/$noteId')({
  beforeLoad: ({ params }) => {
    throw redirect({ to: '/notes/$noteId', params, replace: true })
  },
})
