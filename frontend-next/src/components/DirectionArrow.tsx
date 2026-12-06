import { directionArrow, directionLabel } from '../interactions'

// Who started an interaction, as an arrow beside its kind badge. The label is
// what a screen reader says and what a hover shows.
export function DirectionArrow({ direction }: { direction: string }) {
  const label = directionLabel(direction)
  return (
    <span className="direction-arrow" role="img" aria-label={label} title={label}>
      {directionArrow(direction)}
    </span>
  )
}
