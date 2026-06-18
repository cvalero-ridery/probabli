import { useMemo } from 'react'
import { useQueries } from '@tanstack/react-query'
import { Activity } from 'lucide-react'
import { api } from '../../services/api'
import { useForecastDates } from '../../hooks/usePredictions'
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from '../../components/ui/card'
import { HeatmapGrid } from '../../components/HeatmapGrid/HeatmapGrid'

const DAY_NAMES = ['Dom', 'Lun', 'Mar', 'Mié', 'Jue', 'Vie', 'Sáb']

function formatDayLabel(iso: string): string {
  const d = new Date(`${iso}T12:00:00`)
  return `${DAY_NAMES[d.getDay()]} ${d.getDate()}/${d.getMonth() + 1}`
}

interface Props {
  driverId: number
  selectedDate: string
}

export function DriverForecastHeatmap({ driverId, selectedDate }: Props) {
  const { data: forecast, isLoading: datesLoading } = useForecastDates()
  const dates = forecast?.forecast_dates ?? []

  const dayQueries = useQueries({
    queries: dates.map(date => ({
      queryKey: ['driver', driverId, date],
      queryFn: () => api.getPredictions(date, 0, driverId),
      enabled: driverId > 0 && dates.length > 0,
      staleTime: 5 * 60 * 1000,
    })),
  })

  const rows = useMemo(() => {
    return dates.map((date, i) => {
      const driver = dayQueries[i]?.data?.drivers[0]
      const byHour = new Map(driver?.hours.map(h => [h.hour, h.probability_connected]) ?? [])
      return {
        label: formatDayLabel(date),
        values: Array.from({ length: 24 }, (_, h) => byHour.get(h) ?? 0),
      }
    })
  }, [dates, dayQueries])

  const loading = datesLoading || dayQueries.some(q => q.isLoading)
  const highlightRow = dates.indexOf(selectedDate)

  if (!loading && rows.length === 0) return null

  return (
    <Card className="w-full">
      <CardHeader className="pb-2 px-4 pt-4">
        <CardTitle className="text-sm font-semibold leading-snug">Predicción 5 días</CardTitle>
        <CardDescription className="text-xs leading-snug">
          Probabilidad de conexión por hora
        </CardDescription>
      </CardHeader>
      <CardContent className="px-4 pb-4">
        {loading ? (
          <div className="py-12 flex flex-col items-center gap-2 text-muted-foreground">
            <Activity className="w-5 h-5 animate-pulse" />
            <span className="text-xs">Cargando heatmap...</span>
          </div>
        ) : (
          <HeatmapGrid
            rows={rows}
            orientation="vertical"
            cellSize="fluid"
            highlightColumn={highlightRow >= 0 ? highlightRow : undefined}
          />
        )}
      </CardContent>
    </Card>
  )
}
