/**
 * State updater that keeps the previous value when a refresh returns the same data,
 * so background polling does not re-render or re-fit the map for nothing.
 */
export function keepIfEqual<T>(next: T) {
  return (previous: T): T => (JSON.stringify(previous) === JSON.stringify(next) ? previous : next)
}
