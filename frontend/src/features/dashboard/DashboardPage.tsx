import { useState, useMemo, useEffect } from 'react'
import { useNavigate } from 'react-router-dom'
import { Users, TrendingUp, Radio, Search, ChevronRight, RefreshCw, Loader2, Filter, CloudRain } from 'lucide-react'
import { useSummary, usePredictions, useDriverCities } from '../../hooks/usePredictions'
import { useClimateSummary } from '../../hooks/useClimate'
import { useLiveDrivers } from '../../hooks/useLiveDrivers'
import { useHourlyConnectionActuals } from '../../hooks/useHourlyConnectionActuals'
import { usePipelineRefresh } from '../../hooks/usePipeline'
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from '../../components/ui/card'
import { Button } from '../../components/ui/button'
import { Input } from '../../components/ui/input'
import { Badge } from '../../components/ui/badge'
import { DriverFilterMenu } from '../../components/driver-filters/DriverFilterMenu'
import {
  defaultDashboardFilters,
  segmentDrivers,
  getHourProb,
  formatTargetHour,
  getUniqueCities,
  formatCityLabel,
  normalizeCity,
} from '../push-notifications/segmentation'
import { formatHour12 } from '../../lib/formatHour'
import { cn } from '../../lib/utils'
import {
  getLiveDriverById,
  LiveConnectionStatusBadge,
} from '../../components/LiveConnectionStatusBadge'
import { getCaracasDateString, getCaracasHour } from '../../lib/timezone'
import { classifyCarAssignment } from '../../lib/carAssignment'
import { HourlyConnectivityChart } from './HourlyConnectivityChart'

const SHIFT_COLORS: Record<string, string> = {
  Morning: 'bg-amber-500/20 text-amber-400',
  Midday: 'bg-sky-500/20 text-sky-400',
  Afternoon: 'bg-violet-500/20 text-violet-400',
  Night: 'bg-indigo-500/20 text-indigo-400',
  Dawn: 'bg-rose-500/20 text-rose-400',
  Undetermined: 'bg-muted text-muted-foreground',
}

const STATUS_CONFIG: Record<string, { label: string; variant: 'success' | 'warning' | 'muted' }> = {
  active:   { label: 'Activo',    variant: 'success' },
  drifting: { label: 'Irregular', variant: 'warning' },
  inactive: { label: 'Inactivo', variant: 'muted'   },
}

function formatCity(city?: string): string {
  if (!city?.trim()) return '—'
  return formatCityLabel(city)
}

export function DashboardPage() {
  const today = getCaracasDateString()
  const [date, setDate] = useState(today)
  const [selectedHour, setSelectedHour] = useState(getCaracasHour())
  const [search, setSearch] = useState('')
  const [connectedOnly, setConnectedOnly] = useState(false)
  const [filtersOpen, setFiltersOpen] = useState(false)
  const [segmentFilters, setSegmentFilters] = useState(() => defaultDashboardFilters(getCaracasHour()))

  const navigate = useNavigate()
  const { data: summary, isLoading: summaryLoading } = useSummary(date)
  const { data: climateSummary, isLoading: climateLoading } = useClimateSummary(date)
  const { data: predictions, isLoading: driversLoading } = usePredictions(date, 0)
  const { data: apiCities } = useDriverCities()
  const { data: liveData } = useLiveDrivers()
  const liveDrivers = liveData?.drivers
  const { data: hourlyActuals, isLoading: actualsLoading } = useHourlyConnectionActuals(date)
  const { running: pipelineRunning, error: pipelineError, startRefresh } = usePipelineRefresh(date)
  const drivers = predictions?.drivers ?? []

  const isRefreshing = pipelineRunning || driversLoading || summaryLoading

  useEffect(() => {
    setSegmentFilters(f => ({ ...f, targetHour: selectedHour }))
  }, [selectedHour])

  const connectedAtSelectedHour = useMemo(() => {
    const row = hourlyActuals?.hours.find((h) => h.hour === selectedHour)
    return new Set(row?.provider_ids ?? [])
  }, [hourlyActuals, selectedHour])

  const wasConnectedCurrentHour = useMemo(() => {
    if (date !== today) return new Set<number>()
    const row = hourlyActuals?.hours.find((h) => h.hour === getCaracasHour())
    return new Set(row?.was_connected_provider_ids ?? [])
  }, [hourlyActuals, date, today])

  const selectedHourActualCount = connectedAtSelectedHour.size

  const cityOptions = useMemo(() => {
    const seen = new Map<string, string>()
    for (const city of [...(apiCities ?? []), ...getUniqueCities(drivers)]) {
      const key = normalizeCity(city)
      if (!key) continue
      if (!seen.has(key)) seen.set(key, city.trim())
    }
    return [...seen.values()].sort((a, b) => a.localeCompare(b, 'es'))
  }, [drivers, apiCities])

  const filteredDrivers = useMemo(() => {
    let segmented = segmentDrivers(drivers, { ...segmentFilters, targetHour: selectedHour })
    if (connectedOnly) {
      segmented = segmented.filter((d) => connectedAtSelectedHour.has(d.provider_id))
    }
    if (!search) return segmented
    const q = search.toLowerCase()
    return segmented.filter(
      d => String(d.provider_id).includes(search) || d.mongo_id.toLowerCase().includes(q) || (d.city ?? '').toLowerCase().includes(q),
    )
  }, [drivers, segmentFilters, selectedHour, search, connectedOnly, connectedAtSelectedHour])

  const currentHour = getCaracasHour()
  const selectedHourData = summary?.hours.find(h => h.hour === selectedHour)
  const rainHour = date === today ? currentHour : selectedHour
  const currentRainHour = climateSummary?.hours.find(h => h.hour === rainHour)
  const totalDrivers = drivers.length
  const activeCount = drivers.filter(d => d.activity_status === 'active').length

  const resetFilters = () => setSegmentFilters(defaultDashboardFilters(selectedHour))

  const handleRefresh = () => {
    if (!pipelineRunning) startRefresh()
  }

  return (
    <div className="p-6 space-y-6 relative">
      {pipelineRunning && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-background/70 backdrop-blur-sm">
          <div className="flex flex-col items-center gap-3 rounded-lg border border-border bg-card px-8 py-6 shadow-lg">
            <Loader2 className="w-8 h-8 animate-spin text-primary" />
            <p className="text-sm font-medium">Actualizando predicciones...</p>
            <p className="text-xs text-muted-foreground">Ejecutando pipeline — puede tardar varios minutos</p>
          </div>
        </div>
      )}

      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-xl font-bold">Dashboard de Flota</h1>
          <p className="text-sm text-muted-foreground mt-0.5">Predicción de conectividad</p>
        </div>
        <div className="flex items-center gap-2">
          <input type="date" value={date} onChange={e => setDate(e.target.value)}
            className="h-9 rounded-md border border-input bg-background px-3 text-sm focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring" />
          <Button
            variant="outline"
            size="icon"
            onClick={handleRefresh}
            disabled={pipelineRunning}
            title="Ejecutar pipeline y actualizar predicciones"
          >
            <RefreshCw className={cn('w-4 h-4', pipelineRunning && 'animate-spin')} />
          </Button>
        </div>
      </div>

      {pipelineError && (
        <div className="rounded-md border border-destructive/40 bg-destructive/10 px-4 py-2 text-sm text-destructive">
          Error al actualizar: {pipelineError}
        </div>
      )}

      <div className="grid grid-cols-2 lg:grid-cols-5 gap-4">
        <KpiCard icon={<Users className="w-4 h-4 text-muted-foreground" />} label="Total conductores" value={totalDrivers.toLocaleString()} sub={`${activeCount} activos`} loading={driversLoading && !pipelineRunning} />
        <KpiCard icon={<TrendingUp className="w-4 h-4 text-muted-foreground" />} label={`Esperados a las ${formatTargetHour(selectedHour)}`} value={(selectedHourData?.expected_connected_drivers ?? 0).toFixed(1)} sub="conectados (predicción)" loading={summaryLoading && !pipelineRunning} highlight />
        <KpiCard
          icon={<Radio className="w-4 h-4 text-muted-foreground" />}
          label={`Reales a las ${formatTargetHour(selectedHour)}`}
          value={actualsLoading && !hourlyActuals ? '—' : selectedHourActualCount.toLocaleString()}
          sub={date === getCaracasDateString() ? 'tracker · actualiza cada 10s' : 'registro tracker'}
          loading={actualsLoading && !pipelineRunning}
          highlight
        />
        <KpiCard icon={<TrendingUp className="w-4 h-4 text-muted-foreground" />} label="Prob. promedio" value={selectedHourData ? `${(selectedHourData.avg_probability * 100).toFixed(1)}%` : '—'} sub={formatTargetHour(selectedHour)} loading={summaryLoading && !pipelineRunning} />
        <KpiCard
          icon={<CloudRain className="w-4 h-4 text-muted-foreground" />}
          label="Prob. lluvia"
          value={
            currentRainHour?.avg_rain_probability != null
              ? `${(currentRainHour.avg_rain_probability * 100).toFixed(0)}%`
              : '—'
          }
          sub={
            currentRainHour?.max_rain_probability != null
              ? date === today
                ? `máx ${(currentRainHour.max_rain_probability * 100).toFixed(0)}% · ahora (${formatTargetHour(rainHour)}) · Caracas`
                : `máx ${(currentRainHour.max_rain_probability * 100).toFixed(0)}% · ${formatTargetHour(rainHour)} · Caracas`
              : date === today
                ? 'Caracas · ejecuta make climate-forecast'
                : 'Caracas · sin pronóstico'
          }
          loading={climateLoading && !pipelineRunning}
        />
      </div>

      <Card>
        <CardHeader className="pb-3">
          <div className="flex items-center justify-between">
            <div>
              <CardTitle className="text-sm font-semibold">Conectividad por hora</CardTitle>
              <CardDescription>Barras: conductores esperados · área verde: conectados reales (misma escala)</CardDescription>
            </div>
            <span className="text-sm font-mono font-semibold text-primary">{formatHour12(selectedHour)}</span>
          </div>
        </CardHeader>
        <CardContent>
          <HourlyConnectivityChart
            selectedHour={selectedHour}
            onSelectHour={setSelectedHour}
            summaryHours={summary?.hours}
            actualHours={hourlyActuals?.hours}
            loading={summaryLoading && !pipelineRunning}
          />
        </CardContent>
      </Card>

      <Card>
        <CardHeader className="pb-3">
          <div className="flex items-center justify-between flex-wrap gap-2">
            <div>
              <CardTitle className="text-sm font-semibold">Conductores en estudio</CardTitle>
              <CardDescription>
                {filteredDrivers.length} de {totalDrivers} conductores · prob. a las {formatHour12(selectedHour)}
                {connectedOnly && (
                  <span className="ml-1 text-emerald-600 dark:text-emerald-400">
                    · {selectedHourActualCount} conectados (real) en esa hora
                  </span>
                )}
                {liveData?.timestamp && (
                  <span className="ml-1">· live actualizado cada 10s</span>
                )}
              </CardDescription>
            </div>
            <div className="flex items-center gap-2">
              <Button
                variant={connectedOnly ? 'default' : 'outline'}
                size="sm"
                className="h-8 text-xs gap-1.5"
                onClick={() => setConnectedOnly((v) => !v)}
                title="Mostrar solo conductores conectados en la hora seleccionada (tracker)"
              >
                <Filter className="w-3.5 h-3.5" />
                Conectados en hora
              </Button>
              <div className="relative">
                <Search className="absolute left-2.5 top-1/2 -translate-y-1/2 w-3.5 h-3.5 text-muted-foreground" />
                <Input placeholder="Buscar por ID o ciudad..." value={search} onChange={e => setSearch(e.target.value)} className="pl-8 h-8 w-52 text-xs" />
              </div>
              <DriverFilterMenu
                filters={segmentFilters}
                onChange={setSegmentFilters}
                onReset={resetFilters}
                matched={filteredDrivers.length}
                total={totalDrivers}
                chartHour={selectedHour}
                cityOptions={cityOptions}
                open={filtersOpen}
                onOpenChange={setFiltersOpen}
              />
            </div>
          </div>
        </CardHeader>
        <CardContent className="p-0">
          {isRefreshing && drivers.length === 0 ? (
            <div className="py-16 flex flex-col items-center gap-3 text-muted-foreground">
              <RefreshCw className="w-5 h-5 animate-spin" />
              <span className="text-sm">Cargando conductores...</span>
            </div>
          ) : (
            <div className="overflow-auto">
              <table className="w-full text-sm">
                <thead className="border-b border-border">
                  <tr className="text-xs text-muted-foreground">
                    <th className="px-4 py-2.5 text-left font-medium">Driver ID</th>
                    <th className="px-4 py-2.5 text-left font-medium">Mongo ID</th>
                    <th className="px-4 py-2.5 text-left font-medium">Ciudad</th>
                    <th className="px-4 py-2.5 text-left font-medium">ECR</th>
                    <th className="px-4 py-2.5 text-left font-medium">Estado</th>
                    <th className="px-4 py-2.5 text-left font-medium">Carro</th>
                    <th className="px-4 py-2.5 text-left font-medium">Live</th>
                    <th className="px-4 py-2.5 text-left font-medium">Turno</th>
                    <th className="px-4 py-2.5 text-right font-medium">
                      Prob. {formatHour12(selectedHour)}
                    </th>
                    <th className="px-4 py-2.5 text-right font-medium">Perfil</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredDrivers.slice(0, 250).map((d, i) => {
                    const sc = STATUS_CONFIG[d.activity_status] ?? STATUS_CONFIG.inactive
                    const prob = getHourProb(d, selectedHour)
                    const carInfo = classifyCarAssignment(d.has_car_assigned)
                    return (
                      <tr key={d.provider_id}
                        className={cn('border-b border-border/50 cursor-pointer transition-colors hover:bg-accent/50', i % 2 !== 0 && 'bg-muted/20')}
                        onClick={() => navigate(`/driver/${d.provider_id}?date=${date}`)}>
                        <td className="px-4 py-2.5 font-mono text-xs">{d.provider_id}</td>
                        <td className="px-4 py-2.5 font-mono text-xs text-muted-foreground">{d.mongo_id || <span className="opacity-40">—</span>}</td>
                        <td className="px-4 py-2.5 text-xs">{formatCity(d.city)}</td>
                        <td className="px-4 py-2.5">
                          <Badge variant={(d.is_ecr ?? true) ? 'success' : 'muted'} className="text-[10px]">
                            {(d.is_ecr ?? true) ? 'Sí' : 'No'}
                          </Badge>
                        </td>
                        <td className="px-4 py-2.5"><Badge variant={sc.variant}>{sc.label}</Badge></td>
                        <td className="px-4 py-2.5">
                          <Badge
                            variant={carInfo.assigned ? 'success' : 'destructive'}
                            className="text-[10px]"
                            title={carInfo.description}
                          >
                            {carInfo.assigned ? 'Asignado' : 'Sin carro'}
                          </Badge>
                        </td>
                        <td className="px-4 py-2.5">
                          <LiveConnectionStatusBadge
                            driver={getLiveDriverById(liveDrivers, d.provider_id)}
                            wasConnectedThisHour={
                              date === today
                                ? wasConnectedCurrentHour.has(d.provider_id)
                                : false
                            }
                          />
                        </td>
                        <td className="px-4 py-2.5">
                          <span className={cn('inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium', SHIFT_COLORS[d.shift_block] ?? SHIFT_COLORS.Undetermined)}>
                            {d.shift_block}
                          </span>
                        </td>
                        <td className="px-4 py-2.5 text-right">
                          <div className="flex items-center justify-end gap-2">
                            <div className="w-14 h-1.5 rounded-full bg-muted overflow-hidden">
                              <div className="h-full bg-primary rounded-full" style={{ width: `${prob * 100}%` }} />
                            </div>
                            <span className={cn('text-xs font-mono font-semibold w-10', prob >= 0.5 ? 'text-primary' : 'text-muted-foreground')}>
                              {(prob * 100).toFixed(0)}%
                            </span>
                          </div>
                        </td>
                        <td className="px-4 py-2.5 text-right">
                          <Button variant="ghost" size="sm" className="h-7 text-xs gap-1"
                            onClick={e => { e.stopPropagation(); navigate(`/driver/${d.provider_id}?date=${date}`) }}>
                            Ver <ChevronRight className="w-3 h-3" />
                          </Button>
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
              {filteredDrivers.length > 250 && (
                <div className="py-3 text-center text-xs text-muted-foreground border-t border-border">Mostrando 250 de {filteredDrivers.length}</div>
              )}
              {filteredDrivers.length === 0 && (
                <div className="py-12 text-center text-muted-foreground text-sm">Sin resultados — prueba ajustar los filtros</div>
              )}
            </div>
          )}
        </CardContent>
      </Card>
    </div>
  )
}

function KpiCard({ icon, label, value, sub, loading, highlight }: { icon: React.ReactNode; label: string; value: string; sub: string; loading?: boolean; highlight?: boolean }) {
  return (
    <Card className={cn(highlight && 'border-primary/40 bg-primary/5')}>
      <CardContent className="p-4">
        <div className="flex items-center justify-between mb-2"><p className="text-xs text-muted-foreground">{label}</p>{icon}</div>
        {loading ? <div className="h-7 w-16 rounded bg-muted animate-pulse" /> : <p className={cn('text-2xl font-bold', highlight && 'text-primary')}>{value}</p>}
        <p className="text-xs text-muted-foreground mt-1">{sub}</p>
      </CardContent>
    </Card>
  )
}
