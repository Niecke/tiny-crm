import { useLocation } from '@tanstack/react-router'
import { useCallback, useState } from 'react'

// Open on the history entry it was opened on, and only there: any navigation
// closes it — the back button too, which never goes through a link in it, even
// back to an identical URL — without an effect to reset it. Every entry has its
// own key; the href is the fallback.
export function useOpenOnEntry() {
  const entry = useLocation({ select: (l) => l.state.__TSR_key ?? l.href })
  const [openedOn, setOpenedOn] = useState<string | null>(null)
  const setOpen = useCallback((open: boolean) => setOpenedOn(open ? entry : null), [entry])
  return [openedOn === entry, setOpen] as const
}
