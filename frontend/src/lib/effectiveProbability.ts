import type { DriverPrediction, HourPrediction } from '../types/prediction'

/** Best available probability: live → rain → base pipeline. */
export function getEffectiveHourPrediction(hourRow: HourPrediction | undefined): number {
  if (!hourRow) return 0
  if (hourRow.probability_live_adjusted != null) {
    return hourRow.probability_live_adjusted
  }
  if (hourRow.probability_rain_adjusted != null) {
    return hourRow.probability_rain_adjusted
  }
  return hourRow.probability_connected
}

export function getEffectiveHourProb(driver: DriverPrediction, hour: number): number {
  const row = driver.hours.find((h) => h.hour === hour)
  return getEffectiveHourPrediction(row)
}

export function isLiveAdjusted(hourRow: HourPrediction | undefined): boolean {
  if (!hourRow || hourRow.probability_live_adjusted == null) return false
  const baseline = hourRow.probability_rain_adjusted ?? hourRow.probability_connected
  return Math.abs(hourRow.probability_live_adjusted - baseline) > 0.0001
}

export function isRainAdjusted(hourRow: HourPrediction | undefined): boolean {
  if (!hourRow || hourRow.probability_rain_adjusted == null) return false
  return Math.abs(hourRow.probability_rain_adjusted - hourRow.probability_connected) > 0.0001
}
