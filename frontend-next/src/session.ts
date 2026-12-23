import type { QueryClient } from '@tanstack/react-query'
import { clearCardUploads } from './cardUploads'

// Drops what one account left in this tab: the cached answers and the photos
// of its business cards. The next one to sign in here must see neither.
export function releaseSession(queryClient: QueryClient) {
  queryClient.clear()
  clearCardUploads()
}
