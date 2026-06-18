/** Venezuela (Caracas) — same timezone as Redshift predictions and operations. */
const CARACAS_TZ = 'America/Caracas'

export function getCaracasDateString(date = new Date()): string {
  return date.toLocaleDateString('en-CA', { timeZone: CARACAS_TZ })
}

export function getCaracasHour(date = new Date()): number {
  const hour = date.toLocaleString('en-US', {
    timeZone: CARACAS_TZ,
    hour: 'numeric',
    hourCycle: 'h23',
  })
  return parseInt(hour, 10)
}
