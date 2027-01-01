import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useRef, useState } from 'react'
import type { Api } from './api/client'
import type { DealRead, TaskRead } from './api/types'
import { invalidateDeals, isWonSide, type LostDetails, moveDeal, type Stage } from './deals'
import { invalidateSequences } from './sequences'
import { invalidateTasks, linkedTasksQuery } from './tasks'

// The deal's open tasks, as offered for completion: the first page and how many
// there are in all.
export type OpenTasks = { items: TaskRead[]; total: number }

type Move = { deal: DealRead; stage: Stage; lost?: LostDetails; taskIds?: string[] }

// Moving a deal between stages, from the board, the list or its page. A move
// to Lost first asks why (optional — an unexplained loss still beats a deal
// left sitting in negotiation), and winning a deal with open tasks offers to
// complete them (#696); everything else goes straight through. Board caches
// are updated at once, so a dropped card does not jump back while the request
// is on its way.
export function useMoveDeal(api: Api) {
  const queryClient = useQueryClient()
  const [askingWhy, setAskingWhy] = useState<DealRead | null>(null)
  const [askingWon, setAskingWon] = useState<{ deal: DealRead; tasks: OpenTasks } | null>(null)
  // The deal whose tasks are being looked up before a win. The ref blocks a
  // second move at once, so only one dialog can be pending; the state renders.
  const [lookingUp, setLookingUp] = useState<string>()
  const busy = useRef(false)

  const mutation = useMutation({
    mutationFn: ({ deal, stage, lost, taskIds }: Move) => moveDeal(api, deal.id, stage, lost, taskIds),
    onMutate: async ({ deal, stage }) => {
      await queryClient.cancelQueries({ queryKey: ['deals', 'board'] })
      queryClient.setQueriesData<{ items: DealRead[]; total: number }>(
        { queryKey: ['deals', 'board'] },
        (page) =>
          page && {
            ...page,
            items: page.items.map((d) => (d.id === deal.id ? { ...d, stage } : d)),
          },
      )
    },
    onSettled: (_data, _error, { taskIds }) =>
      Promise.all([
        invalidateDeals(queryClient),
        ...(taskIds?.length ? [invalidateTasks(queryClient), invalidateSequences(queryClient)] : []),
      ]),
  })

  const win = async (deal: DealRead) => {
    busy.current = true
    setLookingUp(deal.id)
    let tasks: OpenTasks | undefined
    try {
      tasks = await queryClient.fetchQuery({
        ...linkedTasksQuery(api, { deal_id: deal.id }, false),
        staleTime: 0,
        retry: false,
      })
    } catch {
      // The offer is a convenience and must not block a win.
    }
    busy.current = false
    setLookingUp(undefined)
    if (tasks?.items.length) setAskingWon({ deal, tasks })
    else mutation.mutate({ deal, stage: 'won' })
  }

  return {
    move: (deal: DealRead, stage: Stage) => {
      if (deal.stage === stage || busy.current) return
      if (stage === 'lost') setAskingWhy(deal)
      // Correcting "running" or "completed" back to "won" is not winning it.
      else if (stage === 'won' && !isWonSide(deal.stage)) void win(deal)
      else mutation.mutate({ deal, stage })
    },
    askingWhy,
    confirmLost: (lost: LostDetails, taskIds: string[] = []) => {
      if (askingWhy) mutation.mutate({ deal: askingWhy, stage: 'lost', lost, taskIds })
      setAskingWhy(null)
    },
    cancelLost: () => setAskingWhy(null),
    askingWon,
    confirmWon: (taskIds: string[]) => {
      if (askingWon) mutation.mutate({ deal: askingWon.deal, stage: 'won', taskIds })
      setAskingWon(null)
    },
    cancelWon: () => setAskingWon(null),
    error: mutation.error,
    pendingId: lookingUp ?? (mutation.isPending ? mutation.variables?.deal.id : undefined),
  }
}
