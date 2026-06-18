import { useQuery } from '@tanstack/react-query'
import { fetchConnectionHistory } from '../services/api'
import { LIVE_POLL_INTERVAL } from './useLiveDrivers'

export function useConnectionHistory(providerId: number, date: string, isToday: boolean) {
  return useQuery({
    queryKey: ['connection-history', providerId, date],
    queryFn: () => fetchConnectionHistory(providerId, date, date),
    enabled: providerId > 0 && !!date,
    refetchInterval: isToday ? LIVE_POLL_INTERVAL : false,
    staleTime: isToday ? LIVE_POLL_INTERVAL - 1000 : 5 * 60 * 1000,
  })
}
