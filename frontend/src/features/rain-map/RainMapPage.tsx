/**
 * RainMapPage.tsx — H3 hexagon rain forecast map for Caracas.
 */

import { useEffect, useMemo, useState } from 'react'
import { MapContainer, TileLayer, Polygon, Popup, useMap } from 'react-leaflet'
import { cellToBoundary } from 'h3-js'
import 'leaflet/dist/leaflet.css'
import { CloudRain } from 'lucide-react'

import { useClimateForecastDates, useClimateHexagons, useClimateSummary } from '../../hooks/useClimate'
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from '../../components/ui/card'
import { formatHour12, formatHour12Short } from '../../lib/formatHour'
import { getCaracasDateString, getCaracasHour } from '../../lib/timezone'
import { cn } from '../../lib/utils'
import { Tooltip } from '../../components/ui/tooltip'

const CARACAS_CENTER: [number, number] = [10.48, -66.87]
const DEFAULT_ZOOM = 11

function rainColor(prob: number | null | undefined): string {
  const p = prob ?? 0
  if (p >= 0.75) return '#1e3a8a'
  if (p >= 0.55) return '#2563eb'
  if (p >= 0.40) return '#60a5fa'
  if (p >= 0.25) return '#93c5fd'
  if (p >= 0.10) return '#bfdbfe'
  return '#e0f2fe'
}

function MapResizeFix() {
  const map = useMap()
  useEffect(() => {
    const t = setTimeout(() => map.invalidateSize(), 100)
    return () => clearTimeout(t)
  }, [map])
  return null
}

function HourSelector({
  selectedHour,
  onSelectHour,
  forecastHours,
  currentHour,
  isToday,
}: {
  selectedHour: number
  onSelectHour: (hour: number) => void
  forecastHours: Set<number>
  currentHour: number
  isToday: boolean
}) {
  return (
    <div className="flex gap-1 w-full overflow-x-auto pb-1">
      {Array.from({ length: 24 }, (_, h) => {
        const hasForecast = forecastHours.size === 0 || forecastHours.has(h)
        const isPast = isToday && h < currentHour
        const isCurrent = isToday && h === currentHour
        return (
        <Tooltip
          key={h}
          content={
            !hasForecast
              ? `${formatHour12(h)} · sin pronóstico`
              : isCurrent
                ? `${formatHour12(h)} · hora actual`
                : isPast
                  ? `${formatHour12(h)} · hora pasada`
                  : formatHour12(h)
          }
        >
          <button
            type="button"
            onClick={() => onSelectHour(h)}
            disabled={!hasForecast}
            className={cn(
              'shrink-0 min-w-[2.25rem] h-8 rounded text-[10px] font-mono transition-colors',
              selectedHour === h
                ? 'bg-primary text-primary-foreground'
                : hasForecast
                  ? cn(
                      'bg-muted text-muted-foreground hover:bg-accent hover:text-foreground',
                      isCurrent && 'ring-1 ring-primary/60',
                      isPast && 'opacity-75',
                    )
                  : 'bg-muted/40 text-muted-foreground/40 cursor-not-allowed',
            )}
          >
            {formatHour12Short(h)}
          </button>
        </Tooltip>
      )})}
    </div>
  )
}

function RainLegend() {
  const items = [
    { label: '0–10%', color: '#e0f2fe' },
    { label: '10–25%', color: '#bfdbfe' },
    { label: '25–40%', color: '#93c5fd' },
    { label: '40–55%', color: '#60a5fa' },
    { label: '55–75%', color: '#2563eb' },
    { label: '75%+', color: '#1e3a8a' },
  ]
  return (
    <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
      <span className="font-medium">Prob. lluvia:</span>
      {items.map((item) => (
        <span key={item.label} className="inline-flex items-center gap-1">
          <span className="w-3 h-3 rounded-sm border border-border/50" style={{ background: item.color }} />
          {item.label}
        </span>
      ))}
    </div>
  )
}

export function RainMapPage() {
  const today = getCaracasDateString()
  const { data: datesData } = useClimateForecastDates()
  const availableDates = datesData?.dates?.length ? datesData.dates : [today]

  const [date, setDate] = useState(today)
  const [selectedHour, setSelectedHour] = useState(getCaracasHour())

  const { data: summaryData } = useClimateSummary(date)
  const forecastHours = useMemo(
    () => new Set((summaryData?.hours ?? []).map((h) => h.hour)),
    [summaryData],
  )

  const isToday = date === today
  const currentHour = getCaracasHour()

  useEffect(() => {
    if (availableDates.length && !availableDates.includes(date)) {
      setDate(availableDates[0])
    }
  }, [availableDates, date])

  useEffect(() => {
    if (!summaryData?.hours.length) return
    if (forecastHours.has(selectedHour)) return
    const first = [...summaryData.hours]
      .sort((a, b) => a.hour - b.hour)[0]?.hour
    if (first != null) setSelectedHour(first)
  }, [summaryData, forecastHours, selectedHour])

  const { data: hexData, isLoading } = useClimateHexagons(date, selectedHour)

  const polygons = useMemo(() => {
    return (hexData?.cells ?? []).map((cell) => {
      // Leaflet expects [lat, lng]; do NOT pass formatAsGeoJson=true (that yields [lng, lat]).
      const boundary = cellToBoundary(cell.h3_index) as [number, number][]
      return { ...cell, positions: boundary }
    })
  }, [hexData])

  const avgProb = useMemo(() => {
    const probs = polygons
      .map((p) => p.rain_probability)
      .filter((p): p is number => p != null)
    if (!probs.length) return null
    return probs.reduce((a, b) => a + b, 0) / probs.length
  }, [polygons])

  const maxProb = useMemo(() => {
    const probs = polygons
      .map((p) => p.rain_probability)
      .filter((p): p is number => p != null)
    return probs.length ? Math.max(...probs) : null
  }, [polygons])

  return (
    <div className="p-6 space-y-5">
      <div className="flex items-start justify-between gap-4 flex-wrap">
        <div>
          <div className="flex items-center gap-2">
            <CloudRain className="w-5 h-5 text-primary" />
            <h1 className="text-xl font-bold">Mapa de lluvia</h1>
          </div>
          <p className="text-sm text-muted-foreground mt-0.5">
            Pronóstico por hexágono H3 — Caracas (42 celdas)
          </p>
        </div>
        <div className="flex items-center gap-2">
          <label className="text-xs text-muted-foreground" htmlFor="rain-date">Fecha</label>
          <select
            id="rain-date"
            value={date}
            onChange={(e) => setDate(e.target.value)}
            className="h-9 rounded-md border border-input bg-background px-3 text-sm focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
          >
            {availableDates.map((d) => (
              <option key={d} value={d}>{d}</option>
            ))}
          </select>
        </div>
      </div>

      <Card>
        <CardHeader className="pb-3">
          <div className="flex items-center justify-between flex-wrap gap-2">
            <div>
              <CardTitle className="text-sm font-semibold">Hora local (Caracas)</CardTitle>
              <CardDescription>Selecciona una hora para colorear el mapa</CardDescription>
            </div>
            <span className="text-sm font-mono font-semibold text-primary">{formatHour12(selectedHour)}</span>
          </div>
        </CardHeader>
        <CardContent className="space-y-3">
          <HourSelector
            selectedHour={selectedHour}
            onSelectHour={setSelectedHour}
            forecastHours={forecastHours}
            currentHour={currentHour}
            isToday={isToday}
          />
          {!isLoading && polygons.length === 0 && (
            <p className="text-xs text-amber-600 dark:text-amber-400">
              Sin datos para esta hora. Ejecuta <code className="font-mono">make climate-forecast</code> si el pronóstico no se ha sincronizado.
            </p>
          )}
          <div className="flex flex-wrap gap-4 text-xs text-muted-foreground">
            <span>
              Promedio ciudad:{' '}
              <strong className="text-foreground font-mono">
                {avgProb != null ? `${(avgProb * 100).toFixed(0)}%` : '—'}
              </strong>
            </span>
            <span>
              Máximo celda:{' '}
              <strong className="text-foreground font-mono">
                {maxProb != null ? `${(maxProb * 100).toFixed(0)}%` : '—'}
              </strong>
            </span>
            <span>{polygons.length} hexágonos</span>
          </div>
        </CardContent>
      </Card>

      <Card className="overflow-hidden">
        <CardContent className="p-0">
          <div className="relative h-[520px] w-full">
            {isLoading && (
              <div className="absolute inset-0 z-[500] flex items-center justify-center bg-background/60 text-sm text-muted-foreground">
                Cargando pronóstico...
              </div>
            )}
            <MapContainer
              center={CARACAS_CENTER}
              zoom={DEFAULT_ZOOM}
              style={{ height: '100%', width: '100%' }}
              scrollWheelZoom
            >
              <MapResizeFix />
              <TileLayer
                attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OSM</a>'
                url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png"
              />
              {polygons.map((cell) => (
                <Polygon
                  key={cell.h3_index}
                  positions={cell.positions}
                  pathOptions={{
                    color: '#1e40af',
                    weight: 1,
                    fillColor: rainColor(cell.rain_probability),
                    fillOpacity: 0.65,
                  }}
                >
                  <Popup>
                    <div className="text-xs space-y-1 min-w-[140px]">
                      <p className="font-mono font-semibold">{cell.h3_index}</p>
                      <p>
                        Prob. lluvia:{' '}
                        <strong>
                          {cell.rain_probability != null
                            ? `${(cell.rain_probability * 100).toFixed(0)}%`
                            : '—'}
                        </strong>
                      </p>
                      <p>
                        Lluvia:{' '}
                        <strong>
                          {cell.rain_mm != null ? `${cell.rain_mm.toFixed(1)} mm` : '—'}
                        </strong>
                      </p>
                    </div>
                  </Popup>
                </Polygon>
              ))}
            </MapContainer>
          </div>
          <div className="px-4 py-3 border-t border-border">
            <RainLegend />
          </div>
        </CardContent>
      </Card>
    </div>
  )
}

export default RainMapPage
