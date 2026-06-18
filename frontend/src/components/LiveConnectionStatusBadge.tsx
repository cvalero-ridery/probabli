import {
  DRIVER_CONNECTION_STATUS,
  getDriverConnectionStatus,
  getDriverMapCategory,
  type MapFilterKey,
} from '../lib/driverConnectionStatus'
import {
  resolveHourlyConnectionStatus,
  type HourlyConnectionDetail,
} from '../lib/connectionHistory'
import type { LiveDriverLocation } from '../services/api'
import { cn } from '../lib/utils'

export function getLiveDriverById(
  drivers: LiveDriverLocation[] | undefined,
  providerId: number,
): LiveDriverLocation | undefined {
  return drivers?.find((d) => d.provider_id === providerId)
}

function NoDataBadge({ className }: { className?: string }) {
  return (
    <span
      className={cn(
        'inline-flex items-center rounded-full px-2 py-0.5 text-[10px] font-medium bg-muted text-muted-foreground',
        className,
      )}
    >
      Sin dato
    </span>
  )
}

function HistoricalYesBadge({ className }: { className?: string }) {
  return (
    <span
      className={cn(
        'inline-flex items-center rounded-full px-2 py-0.5 text-[10px] font-medium bg-green-100 text-green-800 dark:bg-green-900/30 dark:text-green-400',
        className,
      )}
    >
      Sí
    </span>
  )
}

function HistoricalNoBadge({ className }: { className?: string }) {
  return (
    <span
      className={cn(
        'inline-flex items-center rounded-full px-2 py-0.5 text-[10px] font-medium bg-gray-100 text-gray-700 dark:bg-gray-800 dark:text-gray-300',
        className,
      )}
    >
      No
    </span>
  )
}

/** Live badge: Esperando viaje, En viaje, or Sin dato. */
export function LiveConnectionStatusBadge({
  driver,
  wasConnectedThisHour,
  className,
}: {
  driver?: LiveDriverLocation
  wasConnectedThisHour?: boolean
  className?: string
}) {
  if (driver) {
    const businessStatus = getDriverConnectionStatus(driver)
    if (businessStatus === 'waiting_trip' || businessStatus === 'on_trip') {
      const category = getDriverMapCategory(driver)
      const config = DRIVER_CONNECTION_STATUS[category]
      return (
        <span
          className={cn(
            'inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10px] font-medium',
            config.badgeClass,
            className,
          )}
        >
          <span className={cn('h-1.5 w-1.5 rounded-full shrink-0', config.dotClass)} />
          {config.shortLabel}
        </span>
      )
    }
  }

  if (wasConnectedThisHour) {
    return <HistoricalYesBadge className={className} />
  }

  return <NoDataBadge className={className} />
}

/** Live badge, or tracker history for a specific hour (profile table). */
export function ConnectionRealStatusBadge({
  liveDriver,
  hourDetail,
  isCurrentHour = false,
  isFutureHour = false,
  className,
}: {
  liveDriver?: LiveDriverLocation
  hourDetail?: HourlyConnectionDetail
  isCurrentHour?: boolean
  isFutureHour?: boolean
  className?: string
}) {
  if (isFutureHour) {
    return null
  }

  if (isCurrentHour) {
    return (
      <LiveConnectionStatusBadge
        driver={liveDriver}
        wasConnectedThisHour={hourDetail?.wasConnected}
        className={className}
      />
    )
  }

  switch (resolveHourlyConnectionStatus(hourDetail)) {
    case 'yes':
      return <HistoricalYesBadge className={className} />
    case 'no':
      return <HistoricalNoBadge className={className} />
    default:
      return <NoDataBadge className={className} />
  }
}

export function liveStatusText(driver?: LiveDriverLocation): string {
  if (!driver) return 'Sin dato'
  const businessStatus = getDriverConnectionStatus(driver)
  if (businessStatus === 'waiting_trip' || businessStatus === 'on_trip') {
    return DRIVER_CONNECTION_STATUS[getDriverMapCategory(driver)].shortLabel
  }
  return 'Sin dato'
}

export function liveStatusCategory(
  driver?: LiveDriverLocation,
): MapFilterKey | 'unknown' {
  if (!driver) return 'unknown'
  return getDriverMapCategory(driver)
}
