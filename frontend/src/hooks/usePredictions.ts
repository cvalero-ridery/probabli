import { useQuery } from '@tanstack/react-query'
import { api } from '../services/api'
import { getCaracasDateString } from '../lib/timezone'

const LIVE_STALE_MS = 60 * 1000

function staleTimeForDate(date?: string) {
  const target = date ?? getCaracasDateString()
  return target === getCaracasDateString() ? LIVE_STALE_MS : 5 * 60 * 1000
}

export function usePredictions(date?: string, minProbability?: number) {
  return useQuery({
    queryKey: ['predictions', date, minProbability],
    queryFn: () => api.getPredictions(date, minProbability),
    staleTime: staleTimeForDate(date),
    refetchInterval: date === getCaracasDateString() || date == null ? LIVE_STALE_MS : false,
  })
}

export function useSummary(date?: string) {
  return useQuery({
    queryKey: ['summary', date],
    queryFn: () => api.getSummary(date),
    staleTime: staleTimeForDate(date),
    refetchInterval: date === getCaracasDateString() || date == null ? LIVE_STALE_MS : false,
  })
}

export function useForecastDates() {
  return useQuery({
    queryKey: ['forecast-dates'],
    queryFn: () => api.getForecastDates(),
    staleTime: 5 * 60 * 1000,
  })
}

export function useDriverPrediction(driverId: number, date?: string) {
  return useQuery({
    queryKey: ['driver', driverId, date],
    queryFn: () => api.getPredictions(date, 0, driverId),
    enabled: driverId > 0,
    staleTime: staleTimeForDate(date),
    refetchInterval: date === getCaracasDateString() || date == null ? LIVE_STALE_MS : false,
  })
}

export function useDrivers(date?: string) {
  return useQuery({
    queryKey: ['drivers', date],
    queryFn: () => api.getDrivers(date),
    staleTime: 5 * 60 * 1000,
  })
}

export function useDriverCities() {
  return useQuery({
    queryKey: ['driver-cities'],
    queryFn: () => api.getDriverCities(),
    staleTime: 5 * 60 * 1000,
  })
}
