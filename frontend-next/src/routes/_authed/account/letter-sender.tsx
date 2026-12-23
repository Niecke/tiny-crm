import { useQuery } from '@tanstack/react-query'
import { createFileRoute, Link } from '@tanstack/react-router'
import { LetterSenderForm } from '../../../components/LetterSenderForm'
import { letterSenderQuery } from '../../../letterSender'

export const Route = createFileRoute('/_authed/account/letter-sender')({
  component: LetterSenderPage,
})

function LetterSenderPage() {
  const { api } = Route.useRouteContext()
  const { data, error, isPending } = useQuery(letterSenderQuery(api))

  return (
    <div className="page page-narrow">
      <Link to="/account" className="back-link">
        ← Account
      </Link>
      <header className="page-header">
        <h1>Letter sender</h1>
        <p>Printed on your letters: the signature, your e-mail address and your booking link.</p>
      </header>

      {isPending ? (
        <p className="muted">Loading…</p>
      ) : error ? (
        <p className="form-error">{error.message}</p>
      ) : (
        <LetterSenderForm
          api={api}
          data={data}
          cancel={
            <Link to="/account" className="button button-quiet">
              Cancel
            </Link>
          }
        />
      )}
    </div>
  )
}
