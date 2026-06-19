/**
 * Driver connection status — derived from MongoDB provider fields synced by the tracker.
 *
 * | is_active | is_approved | is_available | is_trip        | Meaning              | Map pin |
 * |-----------|-------------|--------------|----------------|----------------------|---------|
 * | 1         | 1           | 1            | *              | Está esperando viaje | Green   |
 * | 1         | 1           | 0            | non-empty []   | Está en viaje        | Blue    |
 * | 0         | *           | *            | *              | No está conectado    | Gray    |
 *
 * Any other combination (e.g. active but not approved) is treated as disconnected.
 * Stale GPS (>5 min without events) is shown as a **red** pin, independent of business status.
 */

export type DriverConnectionStatus = 'waiting_trip' | 'on_trip' | 'disconnected'

/** Map filter keys — stale is orthogonal to connection status */
export type MapFilterKey = DriverConnectionStatus | 'stale'

export interface MapFilters extends Record<MapFilterKey, boolean> {}

export const DEFAULT_MAP_FILTERS: MapFilters = {
  waiting_trip: true,
  on_trip: true,
  stale: true,
  disconnected: true,
}

export interface DriverStateFields {
  is_active?: number
  is_approved?: number
  is_available?: number
  is_trip?: unknown
  is_stale?: boolean
}

export function hasActiveTrip(is_trip: unknown): boolean {
  return Array.isArray(is_trip) && is_trip.length > 0
}

export const DRIVER_CONNECTION_STATUS = {
  waiting_trip: {
    label: 'Está esperando viaje',
    shortLabel: 'Esperando viaje',
    pinColor: 'green',
    badgeClass:
      'bg-green-100 text-green-800 dark:bg-green-900/30 dark:text-green-400',
    dotClass: 'bg-green-500',
    textClass: 'text-green-600 dark:text-green-400',
  },
  on_trip: {
    label: 'Está en viaje',
    shortLabel: 'En viaje',
    pinColor: 'blue',
    badgeClass: 'bg-blue-100 text-blue-800 dark:bg-blue-900/30 dark:text-blue-400',
    dotClass: 'bg-blue-500',
    textClass: 'text-blue-600 dark:text-blue-400',
  },
  disconnected: {
    label: 'No está conectado',
    shortLabel: 'No conectado',
    pinColor: 'gray',
    badgeClass: 'bg-gray-100 text-gray-700 dark:bg-gray-800 dark:text-gray-300',
    dotClass: 'bg-gray-400',
    textClass: 'text-gray-500 dark:text-gray-400',
  },
  stale: {
    label: 'Sin señal',
    shortLabel: 'Sin señal',
    pinColor: 'red',
    badgeClass: 'bg-red-100 text-red-800 dark:bg-red-900/30 dark:text-red-400',
    dotClass: 'bg-red-500',
    textClass: 'text-red-600 dark:text-red-400',
  },
} as const

export function isDriverConnectedNow(driver: DriverStateFields | undefined): boolean {
  return driver?.is_active === 1
}

export function getDriverConnectionStatus(
  driver: DriverStateFields,
): DriverConnectionStatus {
  if (driver.is_active !== 1) {
    return 'disconnected'
  }
  if (driver.is_approved === 1 && driver.is_available === 1) {
    return 'waiting_trip'
  }
  if (
    driver.is_approved === 1 &&
    driver.is_available === 0 &&
    hasActiveTrip(driver.is_trip)
  ) {
    return 'on_trip'
  }
  return 'disconnected'
}

export function getDriverMapCategory(driver: DriverStateFields): MapFilterKey {
  if (driver.is_stale) return 'stale'
  return getDriverConnectionStatus(driver)
}

export function driverMatchesFilters(
  driver: DriverStateFields,
  filters: MapFilters,
): boolean {
  return filters[getDriverMapCategory(driver)]
}

export function countByMapCategory(
  drivers: DriverStateFields[],
): Record<MapFilterKey, number> {
  return drivers.reduce(
    (acc, driver) => {
      acc[getDriverMapCategory(driver)] += 1
      return acc
    },
    { waiting_trip: 0, on_trip: 0, stale: 0, disconnected: 0 },
  )
}

/** Stale drivers broken down by underlying business status (before stale override). */
export function countStaleSubdivisions(
  drivers: DriverStateFields[],
): { stale_waiting_trip: number; stale_on_trip: number } {
  return drivers.reduce(
    (acc, driver) => {
      if (!driver.is_stale) return acc
      const status = getDriverConnectionStatus(driver)
      if (status === 'waiting_trip') acc.stale_waiting_trip += 1
      else if (status === 'on_trip') acc.stale_on_trip += 1
      return acc
    },
    { stale_waiting_trip: 0, stale_on_trip: 0 },
  )
}

export function countByConnectionStatus(
  drivers: DriverStateFields[],
): Record<DriverConnectionStatus, number> {
  return drivers.reduce(
    (acc, driver) => {
      acc[getDriverConnectionStatus(driver)] += 1
      return acc
    },
    { waiting_trip: 0, on_trip: 0, disconnected: 0 },
  )
}
