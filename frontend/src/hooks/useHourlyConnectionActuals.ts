import { useQuery } from '@tanstack/react-query'
import { fetchHourlyConnectionActuals } from '../services/api'
import { getCaracasDateString } from '../lib/timezone'
import { LIVE_POLL_INTERVAL } from './useLiveDrivers'

export function useHourlyConnectionActuals(date: string) {
  const isToday = date === getCaracasDateString()

  return useQuery({
    queryKey: ['hourly-connection-actuals', date],
    queryFn: () => fetchHourlyConnectionActuals(date),
    enabled: !!date,
    refetchInterval: isToday ? LIVE_POLL_INTERVAL : false,
    staleTime: isToday ? LIVE_POLL_INTERVAL - 1000 : 5 * 60 * 1000,
  })
}
