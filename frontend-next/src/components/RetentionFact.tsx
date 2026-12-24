import { useQuery } from '@tanstack/react-query'
import { Link } from '@tanstack/react-router'
import type { Api } from '../api/client'
import { recordRetentionQuery, retentionText } from '../retention'
import { Fact } from './RecordPage'

// Whether and when a record is due for deletion (GDPR.md section 3), on the
// organization and contact pages.
export function RetentionFact({ api, kind, id }: { api: Api; kind: 'organization' | 'contact'; id: string }) {
  const { data } = useQuery(recordRetentionQuery(api, kind, id))
  if (!data) return null
  return (
    <Fact label="Data retention">
      {data.status === 'due' ? <Link to="/retention">{retentionText(data)}</Link> : retentionText(data)}
    </Fact>
  )
}
