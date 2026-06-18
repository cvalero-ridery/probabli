import { useMemo } from 'react'
import type { HourlyActualHour } from '../../services/api'
import type { SummaryHour } from '../../types/prediction'
import { formatHour12, formatHour12Short } from '../../lib/formatHour'
import { Tooltip } from '../../components/ui/tooltip'
import { cn } from '../../lib/utils'

const CHART_HEIGHT = 80

interface Props {
  selectedHour: number
  onSelectHour: (hour: number) => void
  summaryHours?: SummaryHour[]
  actualHours?: HourlyActualHour[]
  loading?: boolean
}

function scaleY(value: number, maxValue: number): number {
  if (maxValue <= 0) return CHART_HEIGHT
  return CHART_HEIGHT - Math.max(2, (value / maxValue) * (CHART_HEIGHT - 4))
}

export function HourlyConnectivityChart({
  selectedHour,
  onSelectHour,
  summaryHours,
  actualHours,
  loading,
}: Props) {
  const actualByHour = useMemo(() => {
    const map = new Map<number, number>()
    for (const row of actualHours ?? []) {
      map.set(row.hour, row.connected_count)
    }
    return map
  }, [actualHours])

  const hours = useMemo(
    () =>
      Array.from({ length: 24 }, (_, h) => {
        const hData = summaryHours?.find((x) => x.hour === h)
        const expected = hData?.expected_connected_drivers ?? 0
        const actual = actualByHour.get(h) ?? 0
        const prob = hData?.avg_probability ?? 0
        return { hour: h, expected, actual, prob }
      }),
    [summaryHours, actualByHour],
  )

  const maxValue = useMemo(
    () =>
      Math.max(
        ...hours.map((h) => h.expected),
        ...hours.map((h) => h.actual),
        1,
      ),
    [hours],
  )

  const areaPath = useMemo(() => {
    const topPoints = hours.map(({ hour, actual }) => {
      const x = hour + 0.5
      const y = scaleY(actual, maxValue)
      return `${x},${y}`
    })
    const baseline = `${CHART_HEIGHT}`
    return `M 0.5,${baseline} L ${topPoints.join(' L ')} L 23.5,${baseline} Z`
  }, [hours, maxValue])

  if (loading) {
    return (
      <div className="h-28 flex items-center justify-center text-muted-foreground text-sm">
        Cargando...
      </div>
    )
  }

  return (
    <div>
      <div className="relative h-20 mb-2">
        <div className="relative flex gap-0.5 h-full">
          {hours.map(({ hour, expected, actual, prob }) => {
            const heightPx = scaleY(expected, maxValue)
            const barHeight = CHART_HEIGHT - heightPx
            return (
              <div key={hour} className="flex-1 flex flex-col justify-end h-full">
                <Tooltip
                  wrapperClassName="w-full"
                  content={`${formatHour12(hour)} · ${expected.toFixed(0)} esperados · ${actual} reales · pred. ${(prob * 100).toFixed(1)}%`}
                >
                  <div
                    className={cn(
                      'w-full rounded-t cursor-pointer transition-all',
                      hour === selectedHour
                        ? 'bg-primary/70 ring-1 ring-primary ring-inset'
                        : 'bg-primary/25 hover:bg-primary/40',
                    )}
                    style={{ height: `${barHeight}px` }}
                    onClick={() => onSelectHour(hour)}
                  />
                </Tooltip>
              </div>
            )
          })}
        </div>

        <svg
          className="absolute inset-0 z-10 w-full h-full pointer-events-none"
          viewBox={`0 0 24 ${CHART_HEIGHT}`}
          preserveAspectRatio="none"
          aria-hidden
        >
          <path
            d={areaPath}
            fill="hsl(142 76% 46% / 0.4)"
            stroke="hsl(142 76% 36%)"
            strokeWidth="0.25"
            vectorEffect="non-scaling-stroke"
          />
          <line
            x1={selectedHour + 0.5}
            y1={0}
            x2={selectedHour + 0.5}
            y2={CHART_HEIGHT}
            stroke="hsl(var(--primary))"
            strokeWidth="0.2"
            strokeDasharray="0.6 0.4"
            opacity={0.85}
            vectorEffect="non-scaling-stroke"
          />
        </svg>
      </div>

      <div className="flex gap-0.5 mb-2">
        {Array.from({ length: 24 }, (_, h) => (
          <div key={h} className="flex-1 text-center text-[9px] text-muted-foreground font-mono">
            {h % 4 === 0 ? formatHour12Short(h) : ''}
          </div>
        ))}
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2 text-[10px] text-muted-foreground">
        <div className="flex flex-wrap items-center gap-4">
          <span className="inline-flex items-center gap-1.5">
            <span className="inline-block w-3 h-2.5 rounded-sm bg-primary/40" />
            Esperados (predicción)
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span className="inline-block w-3 h-2.5 rounded-sm bg-emerald-500/40 border border-emerald-600/50" />
            Reales (tracker)
          </span>
        </div>
        <span className="font-mono tabular-nums">máx. {Math.round(maxValue)} conductores</span>
      </div>
    </div>
  )
}
