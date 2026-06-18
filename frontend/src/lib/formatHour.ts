/** Format hour (0–23) as 12-hour clock, e.g. "2:00 p.m." */
export function formatHour12(hour: number): string {
  const h = ((hour % 24) + 24) % 24
  const period = h < 12 ? 'a.m.' : 'p.m.'
  const h12 = h % 12 || 12
  return `${h12}:00 ${period}`
}

/** Compact axis label, e.g. "2p" or "12a" */
export function formatHour12Short(hour: number): string {
  const h = ((hour % 24) + 24) % 24
  const period = h < 12 ? 'a' : 'p'
  const h12 = h % 12 || 12
  return `${h12}${period}`
}
