import { useMutationState } from '@tanstack/react-query'
import { useId } from 'react'

// Which row a list's toggle is still saving. A record page passes a scope, so
// the row stays disabled when the list unmounts and comes back, as on a tab
// switch. Without one the answer is this component's own.
export function useToggleKey(noun: 'task' | 'interaction', scope?: string) {
  const own = useId()
  return ['toggle', noun, scope ?? own] as const
}

export function usePendingId(mutationKey: readonly string[]) {
  return useMutationState({
    filters: { mutationKey, status: 'pending' },
    select: (mutation) => (mutation.state.variables as { id: string }).id,
  }).at(-1)
}
