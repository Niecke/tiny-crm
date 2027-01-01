import { useQuery, useQueryClient } from '@tanstack/react-query'
import { mailFailureQuery } from '../googleSync'
import { Button } from './ui/Button'

// Above every page: a send keeps going when its dialog is closed or left, and a
// failure must not pass for a sent mail.
export function MailFailureNotice() {
  const queryClient = useQueryClient()
  const { data: failure } = useQuery(mailFailureQuery)
  if (!failure) return null
  return (
    <div className="form-error" role="alert">
      <p>
        <strong>
          Problem with your mail “{failure.subject}” to {failure.contactName}.
        </strong>{' '}
        {failure.message}
      </p>
      <Button variant="quiet" onPress={() => queryClient.setQueryData(mailFailureQuery.queryKey, null)}>
        Dismiss
      </Button>
    </div>
  )
}
