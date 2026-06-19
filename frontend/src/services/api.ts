import type {
  PredictionsResponse,
  SummaryResponse,
  DriverListItem,
  PushRequest,
  ClimateForecastSummaryResponse,
  ClimateHexagonsResponse,
  ClimateForecastDatesResponse,
} from '../types/prediction'

export interface ForecastDatesResponse {
  forecast_dates: string[]
  window_start: string | null
  window_end: string | null
}

export interface LiveDriverLocation {
  provider_id: number
  mongo_id?: string
  lat?: number
  lng?: number
  is_active?: number
  is_approved?: number
  is_available?: number
  is_trip?: unknown[]
  location_updated_time?: string
  last_event_at?: string
  is_stale?: boolean
}

export interface LiveDriversResponse {
  timestamp: string
  active_count: number
  approved_count: number
  available_count: number
  stale_count: number
  drivers: LiveDriverLocation[]
}

export interface StateChangeItem {
  id: number
  changed_at: string
  cluster_time?: string
  field_name: string
  new_value?: number
  operation_type?: string
}

export interface DriverStateHistoryResponse {
  provider_id: number
  total_changes: number
  changes: StateChangeItem[]
}

export interface ConnectionHistoryRow {
  connection_date: string
  hour_of_day: number
  connected: boolean
  source: string
  recorded_at: string
}

export interface HourlyActualHour {
  hour: number
  connected_count: number
  provider_ids: number[]
  was_connected_provider_ids: number[]
}

export interface HourlyConnectionActualsResponse {
  date: string
  hours: HourlyActualHour[]
}

const BASE = ''  // proxied by vite in dev, relative in prod

async function apiFetch<T>(path: string, options?: RequestInit): Promise<T> {
  const res = await fetch(BASE + path, options)
  if (!res.ok) throw new Error(`API error ${res.status}: ${await res.text()}`)
  return res.json()
}

export const api = {
  getPredictions: (date?: string, minProbability?: number, driverId?: number) => {
    const params = new URLSearchParams()
    if (date) params.set('date', date)
    if (minProbability != null) params.set('min_probability', String(minProbability))
    if (driverId != null) params.set('driver_id', String(driverId))
    return apiFetch<PredictionsResponse>(`/api/predictions?${params}`)
  },
  getSummary: (date?: string) => {
    const params = new URLSearchParams()
    if (date) params.set('date', date)
    return apiFetch<SummaryResponse>(`/api/predictions/summary?${params}`)
  },
  getForecastDates: () =>
    apiFetch<ForecastDatesResponse>('/api/predictions/forecast-dates'),
  getDrivers: (date?: string) => {
    const params = new URLSearchParams()
    if (date) params.set('date', date)
    return apiFetch<DriverListItem[]>(`/api/drivers?${params}`)
  },
  getDriverCities: () => apiFetch<string[]>('/api/drivers/cities'),
  sendPush: (payload: PushRequest) =>
    apiFetch<{ sent: number; braze_status: number; message: string }>('/api/push', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),
  health: () => apiFetch<{ status: string; last_pipeline_run: string }>('/health'),
  runPipeline: () =>
    apiFetch<{ status: string; started_at: string }>('/api/pipeline/run', { method: 'POST' }),
  getPipelineStatus: () =>
    apiFetch<{ running: boolean; error: string | null; started_at: string | null; finished_at: string | null }>(
      '/api/pipeline/status',
    ),
  getClimateSummary: (date: string) =>
    apiFetch<ClimateForecastSummaryResponse>(`/api/climate/forecast/summary?date=${encodeURIComponent(date)}`),
  getClimateHexagons: (date: string, hour: number) => {
    const params = new URLSearchParams({ date, hour: String(hour) })
    return apiFetch<ClimateHexagonsResponse>(`/api/climate/forecast/hexagons?${params}`)
  },
  getClimateForecastDates: () =>
    apiFetch<ClimateForecastDatesResponse>('/api/climate/forecast/dates'),
}

export async function fetchLiveDrivers(): Promise<LiveDriversResponse> {
  return apiFetch<LiveDriversResponse>('/api/connections/live')
}

export async function fetchDriverStateHistory(
  provider_id: number,
  limit = 50,
): Promise<DriverStateHistoryResponse> {
  return apiFetch<DriverStateHistoryResponse>(
    `/api/connections/driver/${provider_id}/state-history?limit=${limit}`,
  )
}

export async function fetchConnectionHistory(
  driverId: number,
  dateFrom: string,
  dateTo: string,
): Promise<ConnectionHistoryRow[]> {
  const params = new URLSearchParams({
    driver_id: String(driverId),
    date_from: dateFrom,
    date_to: dateTo,
  })
  return apiFetch<ConnectionHistoryRow[]>(`/api/connections/history?${params}`)
}

export async function fetchHourlyConnectionActuals(
  date: string,
): Promise<HourlyConnectionActualsResponse> {
  const params = new URLSearchParams({ date })
  return apiFetch<HourlyConnectionActualsResponse>(
    `/api/connections/hourly-actuals?${params}`,
  )
}
