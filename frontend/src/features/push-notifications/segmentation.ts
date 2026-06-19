import type { DriverPrediction } from '../../types/prediction'
import type { LiveDriverLocation } from '../../services/api'
import { getEffectiveHourProb } from '../../lib/effectiveProbability'
import { isDriverConnectedNow } from '../../lib/driverConnectionStatus'
import { formatHour12 } from '../../lib/formatHour'

export type ShiftBlock = DriverPrediction['shift_block']
export type ActivityStatus = DriverPrediction['activity_status']
export type CampaignGoal = 'reactivate' | 'high_connectivity'
export type StudyFilter = 'all' | 'in_study' | 'out_study'
export type ProbPreset =
  | 'reactivate_30'
  | 'reactivate_15'
  | 'reactivate_05'
  | 'connect_50'
  | 'connect_70'
  | 'connect_80'
  | 'custom'

export interface SegmentFilters {
  date: string
  targetHour: number
  campaignGoal: CampaignGoal
  probPreset: ProbPreset
  minProb: number
  maxProb: number
  shiftBlocks: ShiftBlock[]
  activityStatuses: ActivityStatus[]
  cities: string[]
  requireMongoId: boolean
  peakHourMatch: boolean
  minActiveHours: number
  minActiveHourProb: number
  studyFilter: StudyFilter
  excludeLiveConnected: boolean
  excludeLiveDisconnected: boolean
  requireCarAssigned: boolean
}

export function normalizeCity(city: string | undefined | null): string {
  return (city ?? '').trim().toLowerCase()
}

export function formatCityLabel(city: string): string {
  return city.trim().replace(/\b\w/g, c => c.toUpperCase())
}

export function getUniqueCities(drivers: DriverPrediction[]): string[] {
  const seen = new Map<string, string>()
  for (const d of drivers) {
    const raw = d.city?.trim()
    if (!raw) continue
    const key = normalizeCity(raw)
    if (!seen.has(key)) seen.set(key, raw)
  }
  return [...seen.values()].sort((a, b) => a.localeCompare(b, 'es'))
}

export const STUDY_FILTER_OPTIONS: { value: StudyFilter; label: string }[] = [
  { value: 'all', label: 'Todos' },
  { value: 'in_study', label: 'En estudio' },
  { value: 'out_study', label: 'Fuera de estudio' },
]

export const SHIFT_OPTIONS: { value: ShiftBlock; label: string; hint: string }[] = [
  { value: 'Dawn', label: 'Madrugada', hint: '12–5 a.m.' },
  { value: 'Morning', label: 'Mañana', hint: '6–10 a.m.' },
  { value: 'Midday', label: 'Mediodía', hint: '11 a.m.–2 p.m.' },
  { value: 'Afternoon', label: 'Tarde', hint: '3–7 p.m.' },
  { value: 'Night', label: 'Noche', hint: '8–11 p.m.' },
  { value: 'Undetermined', label: 'Sin turno', hint: 'Baja señal' },
]

export const STATUS_OPTIONS: { value: ActivityStatus; label: string }[] = [
  { value: 'active', label: 'Activo' },
  { value: 'drifting', label: 'Irregular' },
  { value: 'inactive', label: 'Inactivo' },
]

export const REACTIVATE_PRESETS: { value: ProbPreset; label: string; min: number; max: number }[] = [
  { value: 'reactivate_30', label: 'Baja ≤30%', min: 0, max: 0.3 },
  { value: 'reactivate_15', label: 'Muy baja ≤15%', min: 0, max: 0.15 },
  { value: 'reactivate_05', label: 'Crítica ≤5%', min: 0, max: 0.05 },
  { value: 'custom', label: 'Personalizado', min: 0, max: 1 },
]

export const CONNECT_PRESETS: { value: ProbPreset; label: string; min: number; max: number }[] = [
  { value: 'connect_50', label: 'Media ≥50%', min: 0.5, max: 1 },
  { value: 'connect_70', label: 'Alta ≥70%', min: 0.7, max: 1 },
  { value: 'connect_80', label: 'Muy alta ≥80%', min: 0.8, max: 1 },
  { value: 'custom', label: 'Personalizado', min: 0, max: 1 },
]

export function presetsForGoal(goal: CampaignGoal) {
  return goal === 'reactivate' ? REACTIVATE_PRESETS : CONNECT_PRESETS
}

export function defaultSegmentFilters(date: string, hour: number): SegmentFilters {
  return {
    date,
    targetHour: hour,
    campaignGoal: 'reactivate',
    probPreset: 'reactivate_30',
    minProb: 0,
    maxProb: 0.3,
    shiftBlocks: [],
    activityStatuses: ['active', 'drifting', 'inactive'],
    cities: [],
    requireMongoId: false,
    peakHourMatch: false,
    minActiveHours: 0,
    minActiveHourProb: 0.3,
    studyFilter: 'all',
    excludeLiveConnected: false,
    excludeLiveDisconnected: false,
    requireCarAssigned: false,
  }
}

export function getHourProb(driver: DriverPrediction, hour: number): number {
  return getEffectiveHourProb(driver, hour)
}

export function getPeakHour(driver: DriverPrediction): { hour: number; prob: number } {
  return driver.hours.reduce(
    (best, h) => (h.probability_connected > best.prob ? { hour: h.hour, prob: h.probability_connected } : best),
    { hour: 0, prob: 0 },
  )
}

export function countHoursAbove(driver: DriverPrediction, threshold: number): number {
  return driver.hours.filter(h => h.probability_connected >= threshold).length
}

export function segmentDrivers(
  drivers: DriverPrediction[],
  filters: SegmentFilters,
  liveByProviderId?: Map<number, LiveDriverLocation>,
): DriverPrediction[] {
  const minProb = Math.min(filters.minProb, filters.maxProb)
  const maxProb = Math.max(filters.minProb, filters.maxProb)
  const applyLiveFilter = Boolean(
    liveByProviderId && (filters.excludeLiveConnected || filters.excludeLiveDisconnected),
  )

  return drivers.filter(driver => {
    const prob = getHourProb(driver, filters.targetHour)

    if (prob < minProb || prob > maxProb) return false
    if (filters.shiftBlocks.length > 0 && !filters.shiftBlocks.includes(driver.shift_block)) return false
    if (filters.activityStatuses.length > 0 && !filters.activityStatuses.includes(driver.activity_status)) return false
    if (filters.cities.length > 0) {
      const driverCity = normalizeCity(driver.city)
      if (!filters.cities.some(c => normalizeCity(c) === driverCity)) return false
    }
    if (filters.requireMongoId && !driver.mongo_id?.trim()) return false
    if (filters.peakHourMatch && getPeakHour(driver).hour !== filters.targetHour) return false
    if (filters.minActiveHours > 0 && countHoursAbove(driver, filters.minActiveHourProb) < filters.minActiveHours) {
      return false
    }
    if (filters.studyFilter === 'in_study' && !(driver.is_ecr ?? true)) return false
    if (filters.studyFilter === 'out_study' && (driver.is_ecr ?? true)) return false
    if (filters.requireCarAssigned && !driver.has_car_assigned) return false

    if (applyLiveFilter) {
      const live = liveByProviderId!.get(driver.provider_id)
      const connectedNow = isDriverConnectedNow(live)
      if (filters.excludeLiveConnected && connectedNow) return false
      if (filters.excludeLiveDisconnected && !connectedNow) return false
    }

    return true
  })
}

export function applyProbPreset(filters: SegmentFilters, preset: ProbPreset): SegmentFilters {
  const def = presetsForGoal(filters.campaignGoal).find(p => p.value === preset)
  if (!def || preset === 'custom') return { ...filters, probPreset: preset }
  return { ...filters, probPreset: preset, minProb: def.min, maxProb: def.max }
}

export function applyCampaignGoal(filters: SegmentFilters, goal: CampaignGoal): SegmentFilters {
  const presets = presetsForGoal(goal)
  const first = presets[0]
  return {
    ...filters,
    campaignGoal: goal,
    probPreset: first.value,
    minProb: first.min,
    maxProb: first.max,
  }
}

export function probRangeLabel(filters: SegmentFilters): string {
  if (filters.campaignGoal === 'reactivate') {
    return `Prob ≤ ${(filters.maxProb * 100).toFixed(0)}%`
  }
  if (filters.probPreset === 'custom') {
    return `Prob ${(filters.minProb * 100).toFixed(0)}–${(filters.maxProb * 100).toFixed(0)}%`
  }
  return `Prob ≥ ${(filters.minProb * 100).toFixed(0)}%`
}

export function activeFilterLabels(filters: SegmentFilters): string[] {
  const labels: string[] = [
    filters.campaignGoal === 'reactivate' ? 'Reactivación' : 'Alta conectividad',
    probRangeLabel(filters),
  ]

  if (filters.shiftBlocks.length > 0) {
    const names = filters.shiftBlocks.map(s => SHIFT_OPTIONS.find(o => o.value === s)?.label ?? s)
    labels.push(`Turno: ${names.join(', ')}`)
  }

  if (filters.activityStatuses.length > 0 && filters.activityStatuses.length < STATUS_OPTIONS.length) {
    const names = filters.activityStatuses.map(s => STATUS_OPTIONS.find(o => o.value === s)?.label ?? s)
    labels.push(`Estado: ${names.join(', ')}`)
  }

  if (filters.cities.length > 0) {
    labels.push(`Ciudad: ${filters.cities.map(formatCityLabel).join(', ')}`)
  }

  if (filters.requireMongoId) labels.push('Solo con mongo_id')
  if (filters.peakHourMatch) labels.push('Hora pico = objetivo')
  if (filters.minActiveHours > 0) {
    labels.push(`≥${filters.minActiveHours}h activas (≥${(filters.minActiveHourProb * 100).toFixed(0)}%)`)
  }
  if (filters.studyFilter !== 'all') {
    const label = STUDY_FILTER_OPTIONS.find(o => o.value === filters.studyFilter)?.label
    if (label) labels.push(label)
  }
  if (filters.excludeLiveConnected) labels.push('Excl. conectados ahora')
  if (filters.excludeLiveDisconnected) labels.push('Excl. desconectados ahora')
  if (filters.requireCarAssigned) labels.push('Solo con carro asignado')

  return labels
}

export function breakdownByShift(drivers: DriverPrediction[]): Record<ShiftBlock, number> {
  const counts = Object.fromEntries(SHIFT_OPTIONS.map(o => [o.value, 0])) as Record<ShiftBlock, number>
  for (const d of drivers) counts[d.shift_block] = (counts[d.shift_block] ?? 0) + 1
  return counts
}

export function breakdownByStatus(drivers: DriverPrediction[]): Record<ActivityStatus, number> {
  const counts: Record<ActivityStatus, number> = { active: 0, drifting: 0, inactive: 0 }
  for (const d of drivers) counts[d.activity_status] += 1
  return counts
}

export function countSendable(drivers: DriverPrediction[]): number {
  return drivers.filter(d => Boolean(d.mongo_id?.trim())).length
}

/** Dashboard default: no probability/shift/status restriction */
export function defaultDashboardFilters(hour: number): SegmentFilters {
  return {
    date: '',
    targetHour: hour,
    campaignGoal: 'high_connectivity',
    probPreset: 'custom',
    minProb: 0,
    maxProb: 1,
    shiftBlocks: [],
    activityStatuses: ['active', 'drifting', 'inactive'],
    cities: [],
    requireMongoId: false,
    peakHourMatch: false,
    minActiveHours: 0,
    minActiveHourProb: 0.3,
    studyFilter: 'all',
    excludeLiveConnected: false,
    excludeLiveDisconnected: false,
    requireCarAssigned: false,
  }
}

export function countActiveSegmentFilters(filters: SegmentFilters, hour: number): number {
  const d = defaultDashboardFilters(hour)
  let n = 0
  if (
    filters.campaignGoal !== d.campaignGoal
    || filters.probPreset !== d.probPreset
    || filters.minProb !== d.minProb
    || filters.maxProb !== d.maxProb
  ) {
    n += 1
  }
  if (filters.shiftBlocks.length > 0) n += 1
  if (filters.activityStatuses.length !== d.activityStatuses.length) n += 1
  if (filters.cities.length > 0) n += 1
  if (filters.requireMongoId) n += 1
  if (filters.peakHourMatch) n += 1
  if (filters.minActiveHours > 0) n += 1
  if (filters.studyFilter !== d.studyFilter) n += 1
  if (filters.excludeLiveConnected) n += 1
  if (filters.excludeLiveDisconnected) n += 1
  if (filters.requireCarAssigned) n += 1
  return n
}

export function formatTargetHour(hour: number): string {
  return formatHour12(hour)
}
