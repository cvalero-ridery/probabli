export interface HourPrediction {
  hour: number
  probability_base: number
  probability_connected: number
  probability_rain_adjusted?: number | null
  probability_live_adjusted?: number | null
}

export interface DriverPrediction {
  provider_id: number
  mongo_id: string
  is_ecr?: boolean
  city?: string
  rain_sensitivity?: number | null
  has_car_assigned?: boolean
  activity_status: 'active' | 'drifting' | 'inactive'
  shift_block: 'Dawn' | 'Morning' | 'Midday' | 'Afternoon' | 'Night' | 'Undetermined'
  hours: HourPrediction[]
}

export interface PredictionsResponse {
  forecast_date: string
  context_bucket: string
  drivers: DriverPrediction[]
}

export interface SummaryHour {
  hour: number
  avg_probability: number
  expected_connected_drivers: number
  driver_count: number
}

export interface SummaryResponse {
  forecast_date: string
  context_bucket: string
  hours: SummaryHour[]
}

export interface DriverListItem {
  provider_id: number
  mongo_id: string
  city?: string
  rain_sensitivity?: number | null
  has_car_assigned?: boolean
  activity_status: 'active' | 'drifting' | 'inactive'
  shift_block: string
}

export interface PushRequest {
  external_user_ids: string[]
  title: string
  body: string
  target_date?: string
  target_hour?: number
}

export interface ClimateForecastHour {
  hour: number
  avg_rain_probability?: number | null
  max_rain_probability?: number | null
  avg_rain_mm?: number | null
}

export interface ClimateForecastSummaryResponse {
  date: string
  hours: ClimateForecastHour[]
}

export interface ClimateHexagonCell {
  h3_index: string
  lat: number
  lng: number
  rain_probability?: number | null
  rain_mm?: number | null
}

export interface ClimateHexagonsResponse {
  date: string
  hour: number
  cells: ClimateHexagonCell[]
}

export interface ClimateForecastDatesResponse {
  dates: string[]
}
