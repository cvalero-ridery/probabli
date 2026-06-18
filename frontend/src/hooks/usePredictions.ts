import { useQuery } from '@tanstack/react-query'
import { api } from '../services/api'

export function usePredictions(date?: string, minProbability?: number) {
  return useQuery({
    queryKey: ['predictions', date, minProbability],
    queryFn: () => api.getPredictions(date, minProbability),
    staleTime: 5 * 60 * 1000,
  })
}

export function useSummary(date?: string) {
  return useQuery({
    queryKey: ['summary', date],
    queryFn: () => api.getSummary(date),
    staleTime: 5 * 60 * 1000,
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
    staleTime: 5 * 60 * 1000,
  })
}

export function useDrivers(date?: string) {
  return useQuery({
    queryKey: ['drivers', date],
    queryFn: () => api.getDrivers(date),
    staleTime: 5 * 60 * 1000,
  })
}
