import { Card, CardContent, CardHeader, CardTitle, CardDescription } from '../../components/ui/card'
import { Badge } from '../../components/ui/badge'
import { cn } from '../../lib/utils'
import { DriverFilterForm } from '../../components/driver-filters/DriverFilterForm'
import {
  type SegmentFilters,
  SHIFT_OPTIONS,
  STATUS_OPTIONS,
  defaultSegmentFilters,
  activeFilterLabels,
  breakdownByShift,
  breakdownByStatus,
  formatTargetHour,
} from './segmentation'

interface Props {
  filters: SegmentFilters
  onChange: (filters: SegmentFilters) => void
  matched: import('../../types/prediction').DriverPrediction[]
  total: number
  sendable: number
  isLoading: boolean
  isError?: boolean
  cityOptions?: string[]
}

export function SegmentationPanel({
  filters,
  onChange,
  matched,
  total,
  sendable,
  isLoading,
  isError,
  cityOptions = [],
}: Props) {
  const today = new Date().toISOString().split('T')[0]
  const defaults = defaultSegmentFilters(today, new Date().getHours())
  const labels = activeFilterLabels(filters)
  const byShift = breakdownByShift(matched)
  const byStatus = breakdownByStatus(matched)
  const isReactivate = filters.campaignGoal === 'reactivate'

  return (
    <Card>
      <CardHeader className="pb-3">
        <CardTitle className="text-sm font-semibold flex items-center gap-2">
          <span className="w-5 h-5 rounded-full bg-primary/10 text-primary text-xs flex items-center justify-center font-bold">1</span>
          Segmentación de audiencia
        </CardTitle>
        <CardDescription>
          Filtra conductores por probabilidad de conexión en la hora objetivo — ideal para campañas de reactivación
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-5">
        <DriverFilterForm
          filters={filters}
          onChange={onChange}
          onReset={() => onChange(defaults)}
          variant="push"
          cityOptions={cityOptions}
        />

        <div className="flex flex-wrap items-center gap-2">
          {labels.map(l => (
            <Badge key={l} variant="secondary" className="text-[10px]">{l}</Badge>
          ))}
        </div>

        <div
          className={cn(
            'rounded-lg border p-3 space-y-3',
            isLoading || isError
              ? 'border-border'
              : matched.length > 0
                ? 'border-primary/30 bg-primary/5'
                : 'border-muted',
          )}
        >
          {isError ? (
            <p className="text-sm text-destructive">Error al cargar predicciones. Verifica que el backend esté activo.</p>
          ) : isLoading ? (
            <span className="text-sm text-muted-foreground">Calculando audiencia...</span>
          ) : (
            <>
              <div>
                <span className="text-lg font-bold text-primary">{matched.length}</span>
                <span className="text-sm text-muted-foreground"> / {total} en segmento</span>
                <p className="text-xs text-muted-foreground mt-0.5">
                  {isReactivate ? 'baja' : 'alta'} probabilidad a las {formatTargetHour(filters.targetHour)} del {filters.date}
                </p>
              </div>

              <div className="flex flex-wrap gap-2 text-xs">
                <Badge variant={sendable > 0 ? 'success' : 'warning'}>
                  {sendable} enviables a Braze
                </Badge>
                {matched.length > 0 && sendable === 0 && (
                  <span className="text-muted-foreground">
                    Ningún conductor tiene mongo_id — puedes ver el segmento pero no enviar aún
                  </span>
                )}
                {total === 0 && (
                  <span className="text-muted-foreground">
                    Sin datos para esta fecha. Ejecuta el pipeline o elige otra fecha.
                  </span>
                )}
              </div>

              {matched.length > 0 && (
                <div className="grid grid-cols-2 gap-3 text-xs">
                  <div>
                    <p className="text-muted-foreground mb-1">Por turno</p>
                    <div className="space-y-0.5">
                      {SHIFT_OPTIONS.filter(o => byShift[o.value] > 0).map(o => (
                        <div key={o.value} className="flex justify-between">
                          <span>{o.label}</span>
                          <span className="font-mono font-medium">{byShift[o.value]}</span>
                        </div>
                      ))}
                    </div>
                  </div>
                  <div>
                    <p className="text-muted-foreground mb-1">Por estado</p>
                    <div className="space-y-0.5">
                      {STATUS_OPTIONS.filter(o => byStatus[o.value] > 0).map(o => (
                        <div key={o.value} className="flex justify-between">
                          <span>{o.label}</span>
                          <span className="font-mono font-medium">{byStatus[o.value]}</span>
                        </div>
                      ))}
                    </div>
                  </div>
                </div>
              )}

              {matched.length === 0 && total > 0 && (
                <p className="text-xs text-muted-foreground">
                  Ningún conductor cumple los filtros. Prueba ampliar el rango de probabilidad o quitar filtros de turno/estado.
                </p>
              )}
            </>
          )}
        </div>
      </CardContent>
    </Card>
  )
}
