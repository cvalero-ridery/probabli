import { useQuery } from '@tanstack/react-query'
import { fetchLiveDrivers } from '../services/api'

/** Same refresh cadence as Conexiones Live map */
export const LIVE_POLL_INTERVAL = 10_000

export function useLiveDrivers() {
  return useQuery({
    queryKey: ['live-drivers'],
    queryFn: fetchLiveDrivers,
    refetchInterval: LIVE_POLL_INTERVAL,
    staleTime: LIVE_POLL_INTERVAL - 1000,
  })
}
