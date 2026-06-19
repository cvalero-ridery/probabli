import type { ConnectionHistoryRow } from '../services/api'

/** Resolved connection outcome for one Caracas hour. */
export type HourlyConnectionStatus = 'yes' | 'no' | 'no_data'

export interface HourlyConnectionDetail {
  /** True when the driver connected at least once in the hour. */
  connected: boolean
  /** Same as connected — kept for callers that used wasConnected. */
  wasConnected: boolean
  status: HourlyConnectionStatus
  /** Filled by continuity inference when no tracker row exists. */
  inferred?: boolean
}

export interface BuildHourlyConnectionOptions {
  currentHour?: number
  isToday?: boolean
  liveConnected?: boolean | null
}

const SOURCE_RANK: Record<string, number> = {
  redshift: 1,
  change_stream: 2,
  hourly_snapshot: 3,
  reconciliation: 4,
  bootstrap_snapshot: 5,
  inferred: 6,
}

export function resolveHourlyConnectionStatus(
  detail?: HourlyConnectionDetail,
): HourlyConnectionStatus {
  if (!detail) return 'no_data'
  return detail.status
}

function completedMaxHour(isToday: boolean, currentHour?: number): number {
  if (isToday && currentHour !== undefined) {
    return Math.max(currentHour - 1, -1)
  }
  return 23
}

function filterObservableRows(
  rows: ConnectionHistoryRow[],
  options?: BuildHourlyConnectionOptions,
): ConnectionHistoryRow[] {
  const { isToday = false, currentHour } = options ?? {}
  if (!isToday || currentHour === undefined) return rows
  const maxHour = completedMaxHour(isToday, currentHour)
  return rows.filter((r) => r.hour_of_day <= maxHour)
}

function resolveWasConnected(hourRows: ConnectionHistoryRow[]): boolean {
  const redshift = hourRows.filter((r) => r.source === 'redshift')
  if (redshift.length > 0) {
    return redshift.some((r) => r.connected)
  }
  return hourRows.some((r) => r.connected)
}

function pickRow(hourRows: ConnectionHistoryRow[]): ConnectionHistoryRow {
  return [...hourRows].sort((a, b) => {
    const rankA = SOURCE_RANK[a.source] ?? 99
    const rankB = SOURCE_RANK[b.source] ?? 99
    if (rankA !== rankB) return rankA - rankB
    return a.recorded_at.localeCompare(b.recorded_at)
  })[0]
}

function lastHourBefore(details: Map<number, HourlyConnectionDetail>, hour: number): number | undefined {
  let best: number | undefined
  for (const h of details.keys()) {
    if (h < hour && (best === undefined || h > best)) best = h
  }
  return best
}

function firstHourAfter(
  details: Map<number, HourlyConnectionDetail>,
  hour: number,
  maxHour: number,
): number | undefined {
  let best: number | undefined
  for (const h of details.keys()) {
    if (h > hour && h <= maxHour && (best === undefined || h < best)) best = h
  }
  return best
}

function setInferred(
  details: Map<number, HourlyConnectionDetail>,
  hour: number,
  connected: boolean,
): void {
  details.set(hour, {
    connected,
    wasConnected: connected,
    status: connected ? 'yes' : 'no',
    inferred: true,
  })
}

function inferConnectionGaps(
  details: Map<number, HourlyConnectionDetail>,
  options?: BuildHourlyConnectionOptions,
): void {
  const { currentHour, isToday = false, liveConnected = null } = options ?? {}
  const maxHour = completedMaxHour(isToday, currentHour)

  for (let hour = 0; hour <= maxHour; hour++) {
    if (details.has(hour)) continue

    const prevHour = lastHourBefore(details, hour)
    if (prevHour === undefined) continue

    const prev = details.get(prevHour)!
    const nextHour = firstHourAfter(details, hour, maxHour)
    const next = nextHour !== undefined ? details.get(nextHour) : undefined

    if (prev.status === 'yes' && next?.status === 'yes') {
      setInferred(details, hour, true)
    } else if (prev.status === 'no' && next?.status === 'no') {
      setInferred(details, hour, false)
    } else if (
      next !== undefined &&
      prev.status !== next.status &&
      (prev.status === 'yes' || prev.status === 'no') &&
      (next.status === 'yes' || next.status === 'no')
    ) {
      setInferred(details, hour, false)
    } else if (
      prev.status === 'yes' &&
      next === undefined &&
      isToday &&
      currentHour !== undefined &&
      hour < currentHour &&
      liveConnected === true
    ) {
      setInferred(details, hour, true)
    }
  }

  if (isToday && currentHour !== undefined) {
    for (const h of details.keys()) {
      if (h > maxHour) details.delete(h)
    }
  }
}

/**
 * Map Caracas hour → connection detail from tracker rows.
 * Sí = connected at least once in the hour; No = records but never connected.
 */
export function buildHourlyConnectionDetailMap(
  rows: ConnectionHistoryRow[],
  options?: BuildHourlyConnectionOptions,
): Map<number, HourlyConnectionDetail> {
  const observable = filterObservableRows(rows, options)
  const byHour = new Map<number, ConnectionHistoryRow[]>()

  for (const row of observable) {
    const list = byHour.get(row.hour_of_day) ?? []
    list.push(row)
    byHour.set(row.hour_of_day, list)
  }

  const result = new Map<number, HourlyConnectionDetail>()

  for (const [hour, hourRows] of byHour) {
    const wasConnected = resolveWasConnected(hourRows)
    const pick = pickRow(hourRows)
    result.set(hour, {
      connected: wasConnected,
      wasConnected,
      status: wasConnected ? 'yes' : 'no',
      inferred: pick.source === 'inferred',
    })
  }

  inferConnectionGaps(result, options)
  return result
}

/** @deprecated Prefer buildHourlyConnectionDetailMap */
export function buildHourlyConnectionMap(
  rows: ConnectionHistoryRow[],
  options?: BuildHourlyConnectionOptions,
): Map<number, boolean> {
  const detail = buildHourlyConnectionDetailMap(rows, options)
  const result = new Map<number, boolean>()
  for (const [hour, { connected }] of detail) {
    if (connected !== undefined) result.set(hour, connected)
  }
  return result
}
