import { useCallback } from 'react'

// On a phone the tab strip can be wider than the screen; a tab opened from a
// link or a reload must not sit off to the side. Returns the ref for the strip.
export function useSelectedTabInView(): (strip: HTMLDivElement | null) => void {
  return useCallback((strip: HTMLDivElement | null) => {
    if (!strip) return
    // Only the strip scrolls: scrollIntoView would move the page as well.
    let shown: Element | null = null
    // Set once the user has handled the strip: from then on only another
    // selection moves it, so a count arriving does not undo their scrolling.
    let handled = false
    const handle = () => {
      handled = true
    }
    const reveal = () => {
      const selected = strip.querySelector('[aria-selected="true"]')
      if (!selected || (handled && selected === shown)) return
      if (selected !== shown) handled = false
      shown = selected
      const outer = strip.getBoundingClientRect()
      const inner = selected.getBoundingClientRect()
      if (inner.right > outer.right) strip.scrollLeft += inner.right - outer.right
      else if (inner.left < outer.left) strip.scrollLeft -= outer.left - inner.left
    }
    strip.addEventListener('pointerdown', handle, { passive: true })
    strip.addEventListener('wheel', handle, { passive: true })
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
    return () => {
      observer.disconnect()
      strip.removeEventListener('pointerdown', handle)
      strip.removeEventListener('wheel', handle)
    }
  }, [])
}
