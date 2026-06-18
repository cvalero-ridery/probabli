/**
 * Rain sensitivity — how much rain affects a driver's likelihood to connect.
 *
 * Backend: rain_sensitivity = rate_connected_rainy - rate_connected_dry
 * Negative → connects less when it rains (rain aversion).
 * Positive → connects more when it rains.
 * null   → insufficient rainy/dry samples, or non-Caracas driver.
 */

export type RainSensitivityLevel = 'high' | 'medium' | 'low' | 'none' | 'rain_lover' | 'unavailable'

export interface RainSensitivityInfo {
  level: RainSensitivityLevel
  label: string
  description: string
  /** Tailwind classes for badge / pill */
  badgeClass: string
  /** Tailwind text color for card title */
  titleClass: string
  /** Formatted delta in percentage points, e.g. "-12.4 pp" */
  deltaLabel: string | null
}

const HIGH_THRESHOLD = -0.15
const MEDIUM_THRESHOLD = -0.05
const RAIN_LOVER_THRESHOLD = 0.05

export function isCaracasCity(city: string | undefined | null): boolean {
  return (city ?? '').trim().toLowerCase() === 'caracas'
}

function formatDelta(sensitivity: number): string {
  const pp = sensitivity * 100
  const sign = pp > 0 ? '+' : ''
  return `${sign}${pp.toFixed(1)} pp`
}

export function classifyRainSensitivity(
  city: string | undefined | null,
  sensitivity: number | null | undefined,
): RainSensitivityInfo {
  if (!isCaracasCity(city)) {
    return {
      level: 'none',
      label: 'No relacionado',
      description: 'Clima de lluvia solo aplica a conductores en Caracas.',
      badgeClass: 'bg-muted text-muted-foreground',
      titleClass: 'text-muted-foreground',
      deltaLabel: null,
    }
  }

  if (sensitivity == null || Number.isNaN(sensitivity)) {
    return {
      level: 'unavailable',
      label: 'Sin datos',
      description: 'Historial insuficiente de horas lluviosas o secas para estimar el efecto.',
      badgeClass: 'bg-muted text-muted-foreground',
      titleClass: 'text-muted-foreground',
      deltaLabel: null,
    }
  }

  if (sensitivity > RAIN_LOVER_THRESHOLD) {
    return {
      level: 'rain_lover',
      label: 'Lluvia lover',
      description: 'Tiende a conectarse más cuando llueve.',
      badgeClass: 'bg-emerald-500/20 text-emerald-400',
      titleClass: 'text-emerald-400',
      deltaLabel: formatDelta(sensitivity),
    }
  }

  if (sensitivity >= 0) {
    return {
      level: 'none',
      label: 'No relacionado',
      description: 'La lluvia no muestra un efecto claro sobre su conexión.',
      badgeClass: 'bg-slate-500/20 text-slate-400',
      titleClass: 'text-slate-400',
      deltaLabel: formatDelta(sensitivity),
    }
  }

  if (sensitivity <= HIGH_THRESHOLD) {
    return {
      level: 'high',
      label: 'Alta sensibilidad',
      description: 'Cuando llueve, conecta notablemente menos que en horas secas.',
      badgeClass: 'bg-red-500/20 text-red-400',
      titleClass: 'text-red-400',
      deltaLabel: formatDelta(sensitivity),
    }
  }

  if (sensitivity <= MEDIUM_THRESHOLD) {
    return {
      level: 'medium',
      label: 'Media sensibilidad',
      description: 'La lluvia reduce de forma moderada su probabilidad de conexión.',
      badgeClass: 'bg-amber-500/20 text-amber-400',
      titleClass: 'text-amber-400',
      deltaLabel: formatDelta(sensitivity),
    }
  }

  return {
    level: 'low',
    label: 'Baja sensibilidad',
    description: 'La lluvia tiene un efecto leve sobre su probabilidad de conexión.',
    badgeClass: 'bg-sky-500/20 text-sky-400',
    titleClass: 'text-sky-400',
    deltaLabel: formatDelta(sensitivity),
  }
}
