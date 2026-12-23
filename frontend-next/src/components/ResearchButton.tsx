import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useRouteContext } from '@tanstack/react-router'
import { useEffect, useRef, useState } from 'react'
import { Radio, RadioGroup } from 'react-aria-components'
import { ApiError } from '../api/client'
import type { ResearchFocus, ResearchTarget } from '../api/types'
import { formatDateTime } from '../format'
import { focusOptions, isActive, latestRunQuery, researchSettingsQuery, startResearch } from '../research'
import { Button } from './ui/Button'
import { Modal } from './ui/Modal'

type Target = { targetType: ResearchTarget; targetId: string }

// "Research with AI" on a contact or organization (#322): pick a focus, and the
// worker does the rest. What it finds waits under Approvals.
export function ResearchButton({ targetType, targetId }: Target) {
  const { api } = useRouteContext({ from: '/_authed' })
  const [isOpen, setOpen] = useState(false)
  const run = useQuery(latestRunQuery(api, targetType, targetId))

  return (
    <>
      <Button variant="quiet" onPress={() => setOpen(true)} isDisabled={isActive(run.data)}>
        Research with AI
      </Button>
      <Modal title="Research with AI" isOpen={isOpen} onOpenChange={setOpen}>
        {isOpen && <ResearchForm targetType={targetType} targetId={targetId} onDone={() => setOpen(false)} />}
      </Modal>
    </>
  )
}

const errors: Record<string, string> = {
  RESEARCH_ALREADY_RUNNING: 'Research on this record is already running.',
  RESEARCH_NOT_CONFIGURED: 'Set up your AI provider first.',
  QUEUE_UNAVAILABLE: 'The job queue cannot be reached. Try again in a moment.',
}

function ResearchForm({ targetType, targetId, onDone }: Target & { onDone: () => void }) {
  const { api } = useRouteContext({ from: '/_authed' })
  const queryClient = useQueryClient()
  const settings = useQuery(researchSettingsQuery(api))
  const [focus, setFocus] = useState<ResearchFocus>('full')
  const runKey = latestRunQuery(api, targetType, targetId).queryKey

  const start = useMutation({
    mutationFn: () => startResearch(api, targetType, targetId, focus),
    onSuccess: (run) => {
      queryClient.setQueryData(runKey, run)
      onDone()
    },
    // A run started elsewhere, or one that could not be queued: show it.
    onError: () => void queryClient.invalidateQueries({ queryKey: runKey }),
  })

  if (settings.isPending) return <p className="muted">Loading…</p>
  if (settings.error) return <p className="form-error">{settings.error.message}</p>

  if (!settings.data.api_base_url) {
    return (
      <div className="quick-form">
        <p>Research uses your own AI provider, and none is set up yet.</p>
        <div className="form-actions">
          <Button variant="quiet" onPress={onDone}>
            Close
          </Button>
          <Link to="/account/ai-research" className="button">
            Set up AI research
          </Link>
        </div>
      </div>
    )
  }

  const detail = start.error instanceof ApiError && typeof start.error.detail === 'string' ? start.error.detail : null

  return (
    <form
      className="quick-form"
      onSubmit={(e) => {
        e.preventDefault()
        start.mutate()
      }}
    >
      <RadioGroup className="research-focus" aria-label="Focus" value={focus} onChange={(v) => setFocus(v as ResearchFocus)}>
        {focusOptions(targetType).map((o) => (
          <Radio key={o.value} value={o.value} className="research-option">
            {o.label}
          </Radio>
        ))}
      </RadioGroup>
      <p className="muted small">
        Sends this record’s name and contact details to your AI provider
        {settings.data.search_provider === 'tavily' && ' and searches for it with Tavily'}. Nothing changes until you
        approve it.
      </p>
      {start.error && (
        <p className="form-error" role="alert">
          {(detail && errors[detail]) || start.error.message}
        </p>
      )}
      <div className="form-actions">
        <Button variant="quiet" onPress={onDone}>
          Cancel
        </Button>
        <Button type="submit" isDisabled={start.isPending}>
          {start.isPending ? 'Starting…' : 'Start research'}
        </Button>
      </div>
    </form>
  )
}

const proposals = (n: number) => `${n} ${n === 1 ? 'proposal' : 'proposals'}`

// What became of the newest run, under the record's header.
export function ResearchStatus({ targetType, targetId }: Target) {
  const { api } = useRouteContext({ from: '/_authed' })
  const queryClient = useQueryClient()
  const { data: run } = useQuery(latestRunQuery(api, targetType, targetId))
  // The run seen on its way, so that its end refreshes Approvals and the badge.
  const waitingFor = useRef<string | null>(null)

  useEffect(() => {
    if (!run) return
    if (isActive(run)) waitingFor.current = run.id
    else if (waitingFor.current === run.id) {
      waitingFor.current = null
      void queryClient.invalidateQueries({ queryKey: ['proposals'] })
    }
  }, [run, queryClient])

  // The live region is always there: one that appears with its text is not
  // announced by every screen reader.
  return (
    <div role="status" className="research-status">
      {run && (
        <p className={run.status === 'failed' ? 'form-error' : 'muted'}>
          {run.status === 'queued' && 'AI research is queued…'}
          {run.status === 'running' && 'AI research is running…'}
          {run.status === 'failed' && `AI research failed: ${run.error}`}
          {run.status === 'succeeded' && (
            <>
              AI research of {formatDateTime(run.finished_at ?? run.created_at)}:{' '}
              {run.proposal_count === 0 ? (
                'nothing new found.'
              ) : run.pending_count === 0 ? (
                `${proposals(run.proposal_count)}, none left to review.`
              ) : (
                <Link to="/approvals">{proposals(run.pending_count)} to review</Link>
              )}
            </>
          )}
        </p>
      )}
    </div>
  )
}
