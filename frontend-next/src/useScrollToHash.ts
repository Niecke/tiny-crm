import { useEffect } from 'react'

// Scrolls to the element a URL's #fragment names once `ready` is true. The
// browser does this on its own only for elements that exist when the page
// loads, and these panels render after their data arrives.
export function useScrollToHash(id: string, ready: boolean) {
  useEffect(() => {
    if (!ready || window.location.hash !== `#${id}`) return
    document.getElementById(id)?.scrollIntoView?.({ block: 'start' })
  }, [id, ready])
}
