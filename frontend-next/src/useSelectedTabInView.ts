import { useCallback } from 'react'

// On a phone the tab strip can be wider than the screen; a tab opened from a
// link or a reload must not sit off to the side. Returns the ref for the strip.
export function useSelectedTabInView(): (strip: HTMLDivElement | null) => void {
  return useCallback((strip: HTMLDivElement | null) => {
    if (!strip) return
    // Only the strip scrolls: scrollIntoView would move the page as well.
    const reveal = () => {
      const selected = strip.querySelector('[aria-selected="true"]')
      if (!selected) return
      const outer = strip.getBoundingClientRect()
      const inner = selected.getBoundingClientRect()
      if (inner.right > outer.right) strip.scrollLeft += inner.right - outer.right
      else if (inner.left < outer.left) strip.scrollLeft -= outer.left - inner.left
    }
    reveal()
    // React Aria fills the strip a render after mounting it, and the counts
    // arrive later still, each moving the tabs after it.
    const observer = new MutationObserver(reveal)
    observer.observe(strip, {
      subtree: true,
      childList: true,
      characterData: true,
      attributeFilter: ['aria-selected'],
    })
    return () => observer.disconnect()
  }, [])
}
