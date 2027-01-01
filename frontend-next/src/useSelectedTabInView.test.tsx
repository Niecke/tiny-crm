import { render, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { useSelectedTabInView } from './useSelectedTabInView'

function Strip({ selected }: { selected?: string }) {
  const ref = useSelectedTabInView()
  return (
    <div ref={ref} data-testid="strip">
      {selected && <button aria-selected="true">{selected}</button>}
    </div>
  )
}

afterEach(() => vi.restoreAllMocks())

// jsdom has no layout: the strip is 100 wide, the selected tab ends at 160.
it('scrolls to a selected tab that appears after the strip', async () => {
  vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (this: Element) {
    return (this.tagName === 'BUTTON' ? { left: 120, right: 160 } : { left: 0, right: 100 }) as DOMRect
  })
  const { rerender, getByTestId } = render(<Strip />)
  const strip = getByTestId('strip')
  Object.defineProperty(strip, 'scrollLeft', { value: 0, writable: true })

  rerender(<Strip selected="Notes" />)

  await waitFor(() => expect(strip.scrollLeft).toBe(60))
})
