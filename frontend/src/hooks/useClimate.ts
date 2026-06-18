import { useQuery } from '@tanstack/react-query'
import { api } from '../services/api'

export function useClimateSummary(date: string, enabled = true) {
  return useQuery({
    queryKey: ['climate-summary', date],
    queryFn: () => api.getClimateSummary(date),
    staleTime: 10 * 60 * 1000,
    enabled,
  })
}

export function useClimateHexagons(date: string, hour: number) {
  return useQuery({
    queryKey: ['climate-hexagons', date, hour],
    queryFn: () => api.getClimateHexagons(date, hour),
    staleTime: 10 * 60 * 1000,
  })
}

export function useClimateForecastDates() {
  return useQuery({
    queryKey: ['climate-forecast-dates'],
    queryFn: () => api.getClimateForecastDates(),
    staleTime: 10 * 60 * 1000,
  })
}
