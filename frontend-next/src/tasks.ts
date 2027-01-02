import { keepPreviousData, type QueryClient, queryOptions, useMutation, useQueryClient } from '@tanstack/react-query'
import { useRef, useState } from 'react'
import { type Api, unwrap } from './api/client'
import type { TaskCreate, TaskRead, TaskSequenceRead, TaskUpdate } from './api/types'
import { PAGE_SIZE, PICKER_LIMIT } from './contacts'
import { endOfLocalDay, localDay } from './format'
import { invalidateSequences } from './sequences'
import { invalidateTags } from './tags'
import { useToggleKey, usePendingId } from './useToggleKey'

// Priority is 0–2 on the model. Low is the default and says nothing, so only
// Medium and High get a badge (PriorityBadge); the text is always there, since
// colour alone fails in grey print and for colour-blind readers (#137).
export const priorityOptions = [
  { value: '0', label: 'Low' },
  { value: '1', label: 'Medium' },
  { value: '2', label: 'High' },
] as const

type Rule = NonNullable<TaskCreate['recurrence_rule']>

export const recurrenceOptions: { value: Rule; label: string; unit: string; units: string }[] = [
  { value: 'daily', label: 'Daily', unit: 'day', units: 'days' },
  { value: 'weekly', label: 'Weekly', unit: 'week', units: 'weeks' },
  { value: 'monthly', label: 'Monthly', unit: 'month', units: 'months' },
  { value: 'yearly', label: 'Yearly', unit: 'year', units: 'years' },
]

export const MAX_RECURRENCE_INTERVAL = 366

// "Repeats weekly", "Repeats every 2 months until 31 Dec 2026".
export function recurrenceLabel(
  task: Pick<TaskRead, 'recurrence_rule' | 'recurrence_interval' | 'recurrence_until'>,
  formatDay: (iso: string) => string,
): string | null {
  const rule = recurrenceOptions.find((o) => o.value === task.recurrence_rule)
  if (!rule) return null
  const every = task.recurrence_interval === 1 ? rule.label.toLowerCase() : `every ${task.recurrence_interval} ${rule.units}`
  return task.recurrence_until ? `Repeats ${every} until ${formatDay(task.recurrence_until)}` : `Repeats ${every}`
}

// Past its due moment and not done. Due dates are filed as 23:59 local, so a
// task due today is not late until the day is over.
export const isOverdue = (task: Pick<TaskRead, 'done' | 'due_date'>, now = Date.now()) =>
  !task.done && task.due_date !== null && task.due_date !== undefined && Date.parse(task.due_date) < now

export type TaskSort = 'due_date' | 'priority'

export const taskSortOptions: { value: TaskSort; label: string }[] = [
  { value: 'due_date', label: 'Due date' },
  { value: 'priority', label: 'Priority' },
]

export type TaskFilters = {
  q?: string
  done?: boolean
  // Only tasks carrying every one of these, picked from GET /tags (#15).
  tags?: string[]
  sort?: TaskSort
  archived?: boolean
  page?: number
}

// Soonest due first, undated last — the API's order — unless `sort` says otherwise.
export const tasksQuery = (api: Api, { q, done, tags, sort, archived, page = 1 }: TaskFilters) =>
  queryOptions({
    queryKey: ['tasks', 'list', { q, done, tags, sort, archived, page }],
    queryFn: () =>
      unwrap(
        api.GET('/tasks/', {
          params: {
            query: {
              search: q || undefined,
              // The archive is read whole, done or not.
              include_done: done || archived || undefined,
              tag: tags?.length ? tags : undefined,
              sort,
              archived: archived || undefined,
              skip: (page - 1) * PAGE_SIZE,
              limit: PAGE_SIZE,
            },
          },
        }),
      ),
    placeholderData: keepPreviousData,
  })

// Open tasks due today or earlier, for the Tasks entry in the nav. "Today"
// is the reader's day: due dates are filed as 23:59 local, so the bound is the
// start of tomorrow here, not on the server.
export const dueCountQuery = (api: Api) =>
  queryOptions({
    queryKey: ['tasks', 'due-count'],
    queryFn: async () => {
      const tomorrow = new Date()
      tomorrow.setHours(24, 0, 0, 0)
      return (await unwrap(api.GET('/tasks/', { params: { query: { due_before: tomorrow.toISOString(), limit: 1 } } })))
        .total
    },
  })

export const taskQuery = (api: Api, id: string) =>
  queryOptions({
    queryKey: ['tasks', 'detail', id],
    queryFn: () => unwrap(api.GET('/tasks/{task_id}', { params: { path: { task_id: id } } })),
  })

// The tasks on one record page. Done ones only on request.
export const linkedTasksQuery = (
  api: Api,
  link: { contact_id?: string; deal_id?: string; interaction_id?: string; profile_id?: string },
  includeDone: boolean,
) =>
  queryOptions({
    queryKey: ['tasks', 'linked', link, includeDone],
    queryFn: () =>
      unwrap(api.GET('/tasks/', { params: { query: { ...link, include_done: includeDone || undefined, limit: 50 } } })),
  })

export const createTask = (api: Api, body: Omit<TaskCreate, 'done' | 'project_ids'>) =>
  unwrap(api.POST('/tasks/', { body: { ...body, done: false, project_ids: [] } }))

// `version` makes the save conditional — see useEditVersion (#142).
export const updateTask = (api: Api, id: string, body: TaskUpdate, version?: number) =>
  unwrap(api.PATCH('/tasks/{task_id}', { params: { path: { task_id: id } }, body: { ...body, version } }))

export const deleteTask = (api: Api, id: string) =>
  unwrap(api.DELETE('/tasks/{task_id}', { params: { path: { task_id: id } } }))

export const archiveTask = (api: Api, id: string) =>
  unwrap(api.POST('/tasks/{task_id}/archive', { params: { path: { task_id: id } } }))

export const restoreTask = (api: Api, id: string) =>
  unwrap(api.POST('/tasks/{task_id}/restore', { params: { path: { task_id: id } } }))

// A task write changes every task list, the record pages' task tabs (all under
// ['tasks']) and the dashboard briefing — and projects, since completing a
// repeating task files its next instance under the same projects.
export const invalidateTasks = (queryClient: QueryClient) =>
  Promise.all([
    queryClient.invalidateQueries({ queryKey: ['tasks'] }),
    queryClient.invalidateQueries({ queryKey: ['briefing'] }),
    queryClient.invalidateQueries({ queryKey: ['projects'] }),
    queryClient.invalidateQueries({ queryKey: ['contacts', 'timeline'] }),
    invalidateTags(queryClient),
    // Completing a profile's review task stamps its "last reviewed" (#110).
    queryClient.invalidateQueries({ queryKey: ['profiles'] }),
    // The overdue-task figures on /numbers.
    queryClient.invalidateQueries({ queryKey: ['metrics'] }),
  ])

// An organization's Tasks tab (#691): the open tasks about its people, its deals
// and what is logged on it.
export const organizationTasksQuery = (api: Api, organizationId: string, page = 1) =>
  queryOptions({
    queryKey: ['tasks', 'by-organization', organizationId, page],
    queryFn: () =>
      unwrap(
        api.GET('/tasks/', {
          params: { query: { organization_id: organizationId, skip: (page - 1) * PAGE_SIZE, limit: PAGE_SIZE } },
        }),
      ),
    placeholderData: keepPreviousData,
  })

// Ticking a task off, wherever it is listed. Completing a repeating task
// leaves it as history and creates the next instance; the server decides
// whether the series has one left (recurrence_until), so the answer is shown
// rather than assumed: `repeated` is the new instance's due date. It lives
// with the list, not the row, because the row is gone once the list refetches.
export function useToggleDone(api: Api, scope?: string) {
  const queryClient = useQueryClient()
  const mutationKey = useToggleKey('task', scope)
  const pendingId = usePendingId(mutationKey)
  const [repeated, setRepeated] = useState<{ title: string; due: string } | null>(null)
  // What ticking off a sequence step did: the next step, or the end (#548).
  const [sequence, setSequence] = useState<TaskSequenceRead | null>(null)
  // What was just ticked off and can be taken back. Not a sequence step:
  // un-ticking does not undo what ticking it set off.
  const [completed, setCompleted] = useState<{ id: string; title: string } | null>(null)
  // Bumped by clear(), so an answer still on its way does not bring a notice back.
  const round = useRef(0)
  // Not mutation.error: a request still on its way when clear() is called must
  // still be able to report that it failed.
  const [error, setError] = useState<Error | null>(null)
  const mutation = useMutation({
    mutationKey,
    mutationFn: (task: Pick<TaskRead, 'id' | 'title' | 'done'>) =>
      unwrap(api.PATCH('/tasks/{task_id}', { params: { path: { task_id: task.id } }, body: { done: !task.done } })),
    onMutate: () => {
      setError(null)
      return { round: round.current }
    },
    onError: setError,
    onSuccess: async (saved, _, started) => {
      if (started.round === round.current) {
        const next = saved.next_occurrence
        setRepeated(next?.due_date ? { title: next.title, due: next.due_date } : null)
        setSequence(saved.sequence ?? null)
        setCompleted(saved.done && !saved.is_sequence_step ? { id: saved.id, title: saved.title } : null)
      }
      await invalidateTasks(queryClient)
      // A sequence moved on, and may have lost the deal.
      if (saved.sequence) await invalidateSequences(queryClient)
    },
  })
  function clear() {
    round.current += 1
    setRepeated(null)
    setSequence(null)
    setCompleted(null)
    setError(null)
  }
  const undo = () => {
    if (completed) mutation.mutate({ ...completed, done: true })
  }
  return { toggle: mutation.mutate, pendingId, error, repeated, sequence, completed, undo, clear }
}

// The days the snooze menu offers, as YYYY-MM-DD. "+1 week" counts from the
// due day when that is still ahead, so it never brings a task forward.
export function snoozeDays(due: string | null | undefined, now: Date) {
  // Calendar arithmetic, not milliseconds: a day is not always 24 hours.
  const plus = (from: Date, days: number) =>
    localDay(new Date(from.getFullYear(), from.getMonth(), from.getDate() + days).toISOString())
  const dueDate = due ? new Date(due) : now
  return {
    tomorrow: plus(now, 1),
    nextMonday: plus(now, (8 - now.getDay()) % 7 || 7),
    nextWeek: plus(dueDate > now ? dueDate : now, 7),
  }
}

// Moving a task's due day without opening it. No `version`: only the due date
// is sent, so there is no edit of someone else's to overwrite.
export function useSnoozeTask(api: Api) {
  const queryClient = useQueryClient()
  const [snoozed, setSnoozed] = useState<{ title: string; day: string } | null>(null)
  const round = useRef(0)
  // As in useToggleDone.
  const [error, setError] = useState<Error | null>(null)
  const mutation = useMutation({
    mutationFn: ({ id, day }: { id: string; title: string; day: string }) =>
      updateTask(api, id, { due_date: endOfLocalDay(day) }),
    onMutate: () => {
      setError(null)
      return { round: round.current }
    },
    onError: setError,
    onSuccess: async (_, { title, day }, started) => {
      if (started.round === round.current) setSnoozed({ title, day })
      await invalidateTasks(queryClient)
    },
  })
  function clear() {
    round.current += 1
    setSnoozed(null)
    setError(null)
  }
  return {
    snooze: mutation.mutate,
    pendingId: mutation.isPending ? mutation.variables.id : undefined,
    error,
    snoozed,
    clear,
  }
}

// Ticking and snoozing on one list. Only the latest action has a notice, so
// starting one clears what came before. Undo belongs to the notice it is on,
// and leaves it there until it has worked.
export function useTaskActions(api: Api) {
  const done = useToggleDone(api)
  const snooze = useSnoozeTask(api)
  return {
    done: {
      ...done,
      toggle: (task: Pick<TaskRead, 'id' | 'title' | 'done'>) => {
        done.clear()
        snooze.clear()
        done.toggle(task)
      },
      undo: () => {
        snooze.clear()
        done.undo()
      },
    },
    snooze: {
      ...snooze,
      snooze: (task: { id: string; title: string; day: string }) => {
        done.clear()
        snooze.clear()
        snooze.snooze(task)
      },
    },
  }
}

// Suggestions for a task picker, by title, open ones first.
export const taskOptionsQuery = (api: Api, search: string) =>
  queryOptions({
    queryKey: ['tasks', 'options', search],
    queryFn: () => unwrap(api.GET('/tasks/', { params: { query: { search: search || undefined, limit: PICKER_LIMIT } } })),
    placeholderData: keepPreviousData,
  })
