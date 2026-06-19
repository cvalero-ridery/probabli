import { useMemo } from 'react'
import { useParams, useSearchParams, useNavigate } from 'react-router-dom'
import { ArrowLeft, User, Clock, Activity, Radio, CloudRain, Zap, Car } from 'lucide-react'
import { useDriverPrediction } from '../../hooks/usePredictions'
import { useClimateSummary } from '../../hooks/useClimate'
import { useLiveDrivers } from '../../hooks/useLiveDrivers'
import { useConnectionHistory } from '../../hooks/useConnectionHistory'
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from '../../components/ui/card'
import { Badge } from '../../components/ui/badge'
import { Button } from '../../components/ui/button'
import { Tooltip } from '../../components/ui/tooltip'
import { cn } from '../../lib/utils'
import { formatHour12, formatHour12Short } from '../../lib/formatHour'
import { buildHourlyConnectionDetailMap } from '../../lib/connectionHistory'
import { getCaracasDateString, getCaracasHour } from '../../lib/timezone'
import { classifyRainSensitivity, isCaracasCity } from '../../lib/rainSensitivity'
import { classifyCarAssignment } from '../../lib/carAssignment'
import {
  getEffectiveHourPrediction,
  isLiveAdjusted,
  isRainAdjusted,
} from '../../lib/effectiveProbability'
import {
  getLiveDriverById,
  ConnectionRealStatusBadge,
  LiveConnectionStatusBadge,
} from '../../components/LiveConnectionStatusBadge'
import { DriverForecastHeatmap } from './DriverForecastHeatmap'

const STATUS_CONFIG: Record<string, { label: string; variant: 'success' | 'warning' | 'muted' }> = {
  active:   { label: 'Activo',    variant: 'success' },
  drifting: { label: 'Irregular', variant: 'warning' },
  inactive: { label: 'Inactivo', variant: 'muted'   },
}

function probCell(p: number) {
  if (p >= 0.75) return 'bg-blue-500 text-white'
  if (p >= 0.55) return 'bg-blue-400 text-white'
  if (p >= 0.40) return 'bg-blue-300 text-slate-900'
  if (p >= 0.25) return 'bg-blue-200 text-slate-900'
  if (p >= 0.10) return 'bg-blue-100 text-slate-700'
  return 'bg-muted text-muted-foreground'
}

export function DriverProfilePage() {
  const { id } = useParams<{ id: string }>()
  const [searchParams] = useSearchParams()
  const navigate = useNavigate()
  const providerId = Number(id)
  const date = searchParams.get('date') ?? getCaracasDateString()
  const today = getCaracasDateString()
  const isToday = date === today
  const currentHour = getCaracasHour()

  const { data, isLoading } = useDriverPrediction(providerId, date)
  const driver = data?.drivers[0]
  const isCaracasDriver = isCaracasCity(driver?.city)
  const { data: climateSummary } = useClimateSummary(date, isCaracasDriver)
  const { data: liveData } = useLiveDrivers()
  const { data: historyRows } = useConnectionHistory(providerId, date, isToday)

  const liveDriver = getLiveDriverById(liveData?.drivers, providerId)

  const hourlyDetails = useMemo(
    () =>
      buildHourlyConnectionDetailMap(historyRows ?? [], {
        currentHour,
        isToday,
        liveConnected: liveDriver?.is_active === 1,
      }),
    [historyRows, currentHour, isToday, liveDriver?.is_active],
  )
  const currentHourDetail = hourlyDetails.get(currentHour)

  const rainByHour = useMemo(() => {
    const map = new Map<number, number | null>()
    if (!isCaracasDriver) return map
    for (const row of climateSummary?.hours ?? []) {
      map.set(row.hour, row.avg_rain_probability ?? null)
    }
    return map
  }, [climateSummary, isCaracasDriver])

  if (isLoading) return (
    <div className="p-8 flex flex-col items-center gap-3 text-muted-foreground">
      <Activity className="w-6 h-6 animate-pulse" /><span className="text-sm">Cargando perfil...</span>
    </div>
  )
  if (!driver) return (
    <div className="p-8">
      <Button variant="ghost" onClick={() => navigate(-1)} className="mb-4 gap-2"><ArrowLeft className="w-4 h-4" /> Volver</Button>
      <p className="text-muted-foreground">Conductor {id} no encontrado para {date}</p>
    </div>
  )

  const sc = STATUS_CONFIG[driver.activity_status] ?? STATUS_CONFIG.inactive
  const rainInfo = classifyRainSensitivity(driver.city, driver.rain_sensitivity)
  const carInfo = classifyCarAssignment(driver.has_car_assigned)
  const maxProb = Math.max(...driver.hours.map(h => h.probability_connected), 0.01)
  const peakHour = driver.hours.reduce((best, h) => h.probability_connected > best.probability_connected ? h : best, driver.hours[0])
  const activeHours = driver.hours.filter(h => h.probability_connected > 0.3).length

  return (
    <div className="p-6 w-full">
      <Button variant="ghost" onClick={() => navigate(-1)} className="gap-2 -ml-2 mb-5"><ArrowLeft className="w-4 h-4" /> Volver</Button>

      <div className="flex flex-col xl:flex-row gap-5 items-start">
        <div className="w-full xl:flex-1 xl:min-w-0 space-y-5">

      <div className="flex items-start gap-3">
        <div className="w-10 h-10 rounded-xl bg-primary/10 flex items-center justify-center shrink-0">
          <User className="w-5 h-5 text-primary" />
        </div>
        <div className="flex-1">
          <div className="flex items-center gap-2 flex-wrap">
            <h1 className="text-lg font-bold">Driver #{driver.provider_id}</h1>
            <Badge variant={sc.variant}>{sc.label}</Badge>
            <span className="inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium bg-violet-500/20 text-violet-400">{driver.shift_block}</span>
            <Tooltip content={rainInfo.description}>
              <span
                className={cn(
                  'inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-medium',
                  rainInfo.badgeClass,
                )}
              >
                <CloudRain className="w-3 h-3" />
                {rainInfo.label}
              </span>
            </Tooltip>
            <Tooltip content={carInfo.description}>
              <span
                className={cn(
                  'inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-medium',
                  carInfo.badgeClass,
                )}
              >
                <Car className="w-3 h-3" />
                {carInfo.label}
              </span>
            </Tooltip>
            {isToday && (
              <LiveConnectionStatusBadge
                driver={liveDriver}
                wasConnectedThisHour={currentHourDetail?.wasConnected}
              />
            )}
          </div>
          {driver.mongo_id && <p className="text-xs text-muted-foreground font-mono mt-1">{driver.mongo_id}</p>}
          {driver.city && (
            <p className="text-xs text-muted-foreground mt-0.5 capitalize">Ciudad: {driver.city}</p>
          )}
        </div>
        <div className="text-right"><p className="text-xs text-muted-foreground">Fecha</p><p className="text-sm font-mono">{date}</p></div>
      </div>

      <div className="grid grid-cols-2 lg:grid-cols-3 xl:grid-cols-6 gap-4">
        <Card><CardContent className="p-4">
          <div className="flex items-center gap-2 mb-1"><Clock className="w-3.5 h-3.5 text-muted-foreground" /><p className="text-xs text-muted-foreground">Hora pico</p></div>
          <p className="text-2xl font-bold">{formatHour12(peakHour?.hour ?? 0)}</p>
          <p className="text-xs text-muted-foreground mt-1">{((peakHour?.probability_connected ?? 0)*100).toFixed(1)}% probabilidad</p>
        </CardContent></Card>
        <Card><CardContent className="p-4">
          <div className="flex items-center gap-2 mb-1"><Activity className="w-3.5 h-3.5 text-muted-foreground" /><p className="text-xs text-muted-foreground">Prob. máxima</p></div>
          <p className="text-2xl font-bold text-primary">{(maxProb*100).toFixed(1)}%</p>
          <p className="text-xs text-muted-foreground mt-1">en el día</p>
        </CardContent></Card>
        <Card><CardContent className="p-4">
          <div className="flex items-center gap-2 mb-1"><Activity className="w-3.5 h-3.5 text-muted-foreground" /><p className="text-xs text-muted-foreground">Horas activas</p></div>
          <p className="text-2xl font-bold">{activeHours}</p>
          <p className="text-xs text-muted-foreground mt-1">con prob &gt; 30%</p>
        </CardContent></Card>
        <Card className={isToday ? 'border-primary/30' : ''}><CardContent className="p-4">
          <div className="flex items-center gap-2 mb-1"><Radio className="w-3.5 h-3.5 text-muted-foreground" /><p className="text-xs text-muted-foreground">Estado live</p></div>
          <div className="mt-1">
            {isToday ? (
              <LiveConnectionStatusBadge
                driver={liveDriver}
                wasConnectedThisHour={currentHourDetail?.wasConnected}
                className="text-xs px-2.5 py-1"
              />
            ) : (
              <span className="text-sm text-muted-foreground">Solo hoy</span>
            )}
          </div>
          <p className="text-xs text-muted-foreground mt-2">
            {isToday ? 'Actualiza cada 10s' : 'Selecciona la fecha de hoy'}
          </p>
        </CardContent></Card>
        <Card><CardContent className="p-4">
          <div className="flex items-center gap-2 mb-1">
            <CloudRain className="w-3.5 h-3.5 text-muted-foreground" />
            <p className="text-xs text-muted-foreground">Sensibilidad lluvia</p>
          </div>
          <p className={cn('text-sm font-bold leading-tight', rainInfo.titleClass)}>
            {rainInfo.label}
          </p>
          {rainInfo.deltaLabel && (
            <p className="text-xs font-mono text-muted-foreground mt-1">{rainInfo.deltaLabel}</p>
          )}
          <p className="text-[10px] text-muted-foreground mt-1.5 leading-snug">{rainInfo.description}</p>
        </CardContent></Card>
        <Card><CardContent className="p-4">
          <div className="flex items-center gap-2 mb-1">
            <Car className="w-3.5 h-3.5 text-muted-foreground" />
            <p className="text-xs text-muted-foreground">Carro asignado</p>
          </div>
          <p className={cn('text-sm font-bold leading-tight', carInfo.titleClass)}>
            {carInfo.label}
          </p>
          <p className="text-xs font-mono text-muted-foreground mt-1">
            {carInfo.assigned ? 'Status 1 · puede trabajar' : 'Sin status 1 · predicción 0'}
          </p>
          <p className="text-[10px] text-muted-foreground mt-1.5 leading-snug">{carInfo.description}</p>
        </CardContent></Card>
      </div>

      <Card className="w-full">
        <CardHeader className="pb-2 px-5 pt-4">
          <CardTitle className="text-sm font-semibold">Probabilidad por hora</CardTitle>
          <CardDescription className="text-xs">Hover para ver detalles</CardDescription>
        </CardHeader>
        <CardContent className="px-5 pb-4">
          <div className="flex gap-1 w-full">
            {driver.hours.map(h => (
              <div key={h.hour} className="flex-1 min-w-0 flex flex-col gap-1.5">
                <div className="text-center text-[9px] text-muted-foreground font-mono h-3">
                  {h.hour % 4 === 0 ? formatHour12Short(h.hour) : ''}
                </div>
                <Tooltip
                  wrapperClassName="w-full"
                  content={`${formatHour12(h.hour)} · ${(h.probability_connected * 100).toFixed(1)}%`}
                >
                  <div
                    className={cn(
                      'w-full h-10 rounded flex items-center justify-center text-xs font-mono transition-all cursor-default',
                      probCell(h.probability_connected),
                      isToday && h.hour === currentHour && 'ring-2 ring-primary ring-offset-1 ring-offset-background',
                    )}
                  >
                    {h.probability_connected >= 0.15 ? `${Math.round(h.probability_connected * 100)}` : ''}
                  </div>
                </Tooltip>
              </div>
            ))}
          </div>
        </CardContent>
      </Card>

      <Card className="w-full">
        <CardHeader className="pb-2 px-5 pt-4">
          <CardTitle className="text-sm font-semibold">Detalle por hora</CardTitle>
          <CardDescription className="text-xs">
            Conexión real: Sí si hubo conexión en la hora; No si hay registro sin conexión; Sin dato si no hay registro; en vivo solo en la hora actual.
            {isCaracasDriver && (
              <span className="block mt-1">
                Final incluye ajuste por lluvia (pronóstico ciudad × sensibilidad del conductor).
              </span>
            )}
          </CardDescription>
        </CardHeader>
        <CardContent className="p-0">
          <table className="w-full text-sm">
            <thead className="border-b border-border">
              <tr className="text-xs text-muted-foreground">
                <th className="px-5 py-2.5 text-left font-medium">Hora</th>
                <th className="px-5 py-2.5 text-right font-medium">Base</th>
                <th className="px-5 py-2.5 text-right font-medium">Final</th>
                <th className="px-5 py-2.5 text-right font-medium">Señal</th>
                <th className="px-5 py-2.5 text-center font-medium">Conexión real</th>
              </tr>
            </thead>
            <tbody>
              {driver.hours.map((h, i) => {
                const isCurrentHour = isToday && h.hour === currentHour
                const isFutureHour = isToday && h.hour > currentHour
                const hourDetail = hourlyDetails.get(h.hour)
                const rainPop = isCaracasDriver ? rainByHour.get(h.hour) : undefined
                const liveAdjusted = isToday ? h.probability_live_adjusted : undefined
                const rainAdjusted = isCaracasDriver ? h.probability_rain_adjusted : undefined
                const finalProb = getEffectiveHourPrediction(h)
                const liveAdjustedActive = isToday && isLiveAdjusted(h)
                const rainAdjustedActive = isRainAdjusted(h) && !liveAdjustedActive
                const finalTooltip = isToday && liveAdjustedActive
                  ? [
                      `Pipeline: ${(h.probability_connected * 100).toFixed(1)}%`,
                      rainAdjusted != null
                        ? `Con lluvia: ${(rainAdjusted * 100).toFixed(1)}%`
                        : null,
                      `Conexión real: ${(liveAdjusted! * 100).toFixed(1)}%`,
                    ]
                      .filter(Boolean)
                      .join(' · ')
                  : isCaracasDriver
                  ? [
                      `Sin lluvia: ${(h.probability_connected * 100).toFixed(1)}%`,
                      rainPop != null ? `Lluvia ciudad: ${(rainPop * 100).toFixed(0)}%` : null,
                      rainAdjustedActive
                        ? `Con ajuste: ${(rainAdjusted! * 100).toFixed(1)}%`
                        : null,
                    ]
                      .filter(Boolean)
                      .join(' · ')
                  : undefined
                return (
                <tr
                  key={h.hour}
                  className={cn(
                    'border-b border-border/50',
                    isCurrentHour && 'bg-primary/10',
                    !isCurrentHour && h.probability_connected >= 0.5 && 'bg-primary/5',
                    !isCurrentHour && h.probability_connected < 0.5 && i % 2 !== 0 && 'bg-muted/20',
                  )}
                >
                  <td className="px-5 py-2 font-mono text-xs">
                    {formatHour12(h.hour)}
                    {isCurrentHour && (
                      <span className="ml-1.5 text-[10px] text-primary font-sans">ahora</span>
                    )}
                  </td>
                  <td className="px-5 py-2 text-right text-xs text-muted-foreground">{(h.probability_base*100).toFixed(1)}%</td>
                  <td className="px-5 py-2 text-right text-xs font-semibold">
                    <Tooltip content={finalTooltip ?? `${(finalProb * 100).toFixed(1)}%`}>
                      <span
                        className={cn(
                          finalProb >= 0.5 ? 'text-primary' : '',
                          liveAdjustedActive && 'text-emerald-600 dark:text-emerald-400',
                          rainAdjustedActive && 'text-sky-600 dark:text-sky-400',
                        )}
                      >
                        {(finalProb * 100).toFixed(1)}%
                        {liveAdjustedActive && (
                          <Zap className="inline w-3 h-3 ml-0.5 opacity-70" aria-hidden />
                        )}
                        {rainAdjustedActive && (
                          <CloudRain className="inline w-3 h-3 ml-0.5 opacity-70" aria-hidden />
                        )}
                      </span>
                    </Tooltip>
                  </td>
                  <td className="px-5 py-2">
                    <div className="flex items-center justify-end">
                      <div className="w-full max-w-32 h-1.5 rounded-full bg-muted overflow-hidden">
                        <div
                          className={cn(
                            'h-full rounded-full',
                            liveAdjustedActive
                              ? 'bg-emerald-500'
                              : rainAdjustedActive
                                ? 'bg-sky-500'
                                : 'bg-primary',
                          )}
                          style={{ width: `${finalProb * 100}%` }}
                        />
                      </div>
                    </div>
                  </td>
                  <td className="px-5 py-2 text-center">
                    <ConnectionRealStatusBadge
                      liveDriver={isCurrentHour ? liveDriver : undefined}
                      hourDetail={hourDetail}
                      isCurrentHour={isCurrentHour}
                      isFutureHour={isFutureHour}
                    />
                  </td>
                </tr>
              )})}
            </tbody>
          </table>
        </CardContent>
      </Card>

        </div>

        <aside className="w-full xl:w-[17rem] xl:shrink-0 xl:sticky xl:top-6 self-start">
          <DriverForecastHeatmap driverId={driver.provider_id} selectedDate={date} />
        </aside>
      </div>
    </div>
  )
}
