/**
 * ConnectionsPage.tsx
 *
 * Pestaña "Conexiones Live" — mapa en tiempo real de conductores activos.
 *
 * Estado del conductor (ver src/lib/driverConnectionStatus.ts):
 *   Esperando viaje (verde) · En viaje (azul) · Desconectado (gris)
 */

import { useCallback, useEffect, useMemo, useState } from 'react'
import { MapContainer, TileLayer, CircleMarker, Popup, useMap } from 'react-leaflet'
import 'leaflet/dist/leaflet.css'

import {
  fetchDriverStateHistory,
  type LiveDriverLocation,
  type StateChangeItem,
} from '../../services/api'
import { useLiveDrivers, LIVE_POLL_INTERVAL } from '../../hooks/useLiveDrivers'
import {
  DEFAULT_MAP_FILTERS,
  DRIVER_CONNECTION_STATUS,
  countByMapCategory,
  countStaleSubdivisions,
  driverMatchesFilters,
  getDriverConnectionStatus,
  getDriverMapCategory,
  type DriverConnectionStatus,
  type MapFilterKey,
  type MapFilters,
} from '../../lib/driverConnectionStatus'
import { Button } from '../../components/ui/button'
import { Input } from '../../components/ui/input'
import { cn } from '../../lib/utils'
import { Search } from 'lucide-react'

const CIRCLE_RADIUS = 9

function circleColorForDriver(driver: LiveDriverLocation): string {
  if (driver.is_stale) return '#ef4444'
  const status = getDriverConnectionStatus(driver)
  if (status === 'waiting_trip') return '#22c55e'
  if (status === 'on_trip') return '#3b82f6'
  return '#9ca3af'
}

const VENEZUELA_CENTER: [number, number] = [10.48, -66.87]
const DEFAULT_ZOOM = 7

function fmtTime(iso?: string): string {
  if (!iso) return '—'
  return new Date(iso).toLocaleTimeString('es-VE', {
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  })
}

function fmtRelative(iso?: string): string {
  if (!iso) return '—'
  const diff = Math.floor((Date.now() - new Date(iso).getTime()) / 1000)
  if (diff < 60) return `hace ${diff}s`
  if (diff < 3600) return `hace ${Math.floor(diff / 60)}m`
  return `hace ${Math.floor(diff / 3600)}h`
}

function ConnectionStatusBadge({ status }: { status: DriverConnectionStatus }) {
  const config = DRIVER_CONNECTION_STATUS[status]
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-xs font-medium ${config.badgeClass}`}
    >
      <span className={`h-2 w-2 rounded-full ${config.dotClass}`} />
      {config.label}
    </span>
  )
}

const FILTER_ORDER: MapFilterKey[] = [
  'waiting_trip',
  'on_trip',
  'stale',
  'disconnected',
]

function MapFiltersBar({
  filters,
  counts,
  onToggle,
  idFilter,
  onIdFilterChange,
}: {
  filters: MapFilters
  counts: Record<MapFilterKey, number>
  onToggle: (key: MapFilterKey) => void
  idFilter: string
  onIdFilterChange: (value: string) => void
}) {
  return (
    <div className="flex flex-wrap items-center gap-2">
      <span className="text-xs font-medium text-muted-foreground">Mostrar:</span>
      {FILTER_ORDER.map((key) => {
        const config = DRIVER_CONNECTION_STATUS[key]
        const active = filters[key]
        return (
          <Button
            key={key}
            type="button"
            size="sm"
            variant="outline"
            onClick={() => onToggle(key)}
            className={cn(
              'h-7 gap-1.5 border px-2.5 text-xs',
              active && 'border-primary/40 bg-accent',
            )}
          >
            <span className={cn('h-2 w-2 rounded-full', config.dotClass)} />
            {config.shortLabel}
            <span className="text-muted-foreground">({counts[key]})</span>
          </Button>
        )
      })}
      <div className="relative ml-auto w-full sm:w-48">
        <Search className="absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
        <Input
          placeholder="ID exacto (ej. 62)..."
          value={idFilter}
          onChange={(e) => onIdFilterChange(e.target.value)}
          className="h-8 pl-8 text-xs"
        />
      </div>
    </div>
  )
}

function DriverPopup({ driver }: { driver: LiveDriverLocation }) {
  const [history, setHistory] = useState<StateChangeItem[] | null>(null)
  const [loadingHistory, setLoadingHistory] = useState(false)
  const status = getDriverConnectionStatus(driver)
  const mapCategory = getDriverMapCategory(driver)

  const loadHistory = useCallback(async () => {
    if (history !== null) return
    setLoadingHistory(true)
    try {
      const res = await fetchDriverStateHistory(driver.provider_id, 10)
      setHistory(res.changes)
    } catch {
      setHistory([])
    } finally {
      setLoadingHistory(false)
    }
  }, [driver.provider_id, history])

  return (
    <div className="min-w-[220px] text-sm">
      <div className="mb-2 border-b pb-2 dark:border-gray-600">
        <p className="font-semibold text-gray-900 dark:text-gray-100">
          Conductor #{driver.provider_id}
        </p>
        {driver.mongo_id && (
          <p className="truncate font-mono text-xs text-gray-500 dark:text-gray-400">
            {driver.mongo_id}
          </p>
        )}
      </div>

      <div className="mb-2 flex flex-wrap gap-1">
        {mapCategory === 'stale' ? (
          <>
            <span
              className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-xs font-medium ${DRIVER_CONNECTION_STATUS.stale.badgeClass}`}
            >
              <span className={`h-2 w-2 rounded-full ${DRIVER_CONNECTION_STATUS.stale.dotClass}`} />
              Sin señal &gt;5 min
            </span>
            <ConnectionStatusBadge status={status} />
          </>
        ) : (
          <ConnectionStatusBadge status={status} />
        )}
      </div>

      <div className="mb-2 space-y-0.5 text-xs text-gray-600 dark:text-gray-400">
        {driver.lat != null && driver.lng != null && (
          <p>
            📍 {driver.lat.toFixed(5)}, {driver.lng.toFixed(5)}
          </p>
        )}
        <p>🕐 Última pos: {fmtTime(driver.location_updated_time)}</p>
        <p>⏱ Actualizado: {fmtRelative(driver.last_event_at)}</p>
        {driver.is_stale && (
          <p className="font-medium text-red-500">⚠ Sin señal &gt;5 min</p>
        )}
      </div>

      <button
        onClick={loadHistory}
        className="mb-1 text-xs text-blue-600 hover:underline dark:text-blue-400"
      >
        {loadingHistory ? 'Cargando historial…' : 'Ver últimos cambios de estado'}
      </button>
      {history && history.length > 0 && (
        <div className="mt-1 max-h-28 space-y-0.5 overflow-y-auto border-t pt-1 dark:border-gray-600">
          {history.map((h) => (
            <div key={h.id} className="text-xs text-gray-600 dark:text-gray-400">
              <span className="text-gray-400">{fmtTime(h.changed_at)}</span>{' '}
              <span className="font-medium text-gray-700 dark:text-gray-300">
                {h.field_name}
              </span>{' '}
              →{' '}
              <span
                className={
                  h.new_value === 1
                    ? 'text-green-600 dark:text-green-400'
                    : 'text-red-600 dark:text-red-400'
                }
              >
                {h.new_value === 1 ? 'ON' : 'OFF'}
              </span>
            </div>
          ))}
        </div>
      )}
      {history && history.length === 0 && (
        <p className="mt-1 text-xs text-gray-400">Sin cambios registrados</p>
      )}
    </div>
  )
}

function RefreshCountdown({ intervalMs }: { intervalMs: number }) {
  const [remaining, setRemaining] = useState(intervalMs / 1000)

  useEffect(() => {
    setRemaining(intervalMs / 1000)
    const interval = setInterval(() => {
      setRemaining((prev) => {
        if (prev <= 1) return intervalMs / 1000
        return prev - 1
      })
    }, 1000)
    return () => clearInterval(interval)
  }, [intervalMs])

  return (
    <span className="text-xs text-gray-500 dark:text-gray-400">
      Actualiza en {remaining}s
    </span>
  )
}

function KpiCard({
  value,
  label,
  color,
}: {
  value: number
  label: string
  color: string
}) {
  return (
    <div className="rounded-lg border bg-card px-4 py-3 text-card-foreground shadow-sm">
      <p className={`text-2xl font-bold ${color}`}>{value.toLocaleString()}</p>
      <p className="mt-0.5 text-xs text-muted-foreground">{label}</p>
    </div>
  )
}

function StaleKpiCard({
  total,
  waitingTrip,
  onTrip,
}: {
  total: number
  waitingTrip: number
  onTrip: number
}) {
  return (
    <div className="rounded-lg border bg-card px-4 py-3 text-card-foreground shadow-sm">
      <p className="text-2xl font-bold text-red-600 dark:text-red-400">
        {total.toLocaleString()}
      </p>
      <p className="mt-0.5 text-xs text-muted-foreground">Sin señal &gt;5min</p>
      <div className="mt-2 space-y-1 border-t border-border pt-2 text-[11px]">
        <div className="flex items-center justify-between gap-2">
          <span className="flex items-center gap-1.5 text-muted-foreground">
            <span className="h-1.5 w-1.5 rounded-full bg-green-500" />
            Esperando viaje
          </span>
          <span className="font-semibold tabular-nums text-green-600 dark:text-green-400">
            {waitingTrip.toLocaleString()}
          </span>
        </div>
        <div className="flex items-center justify-between gap-2">
          <span className="flex items-center gap-1.5 text-muted-foreground">
            <span className="h-1.5 w-1.5 rounded-full bg-blue-500" />
            En viaje
          </span>
          <span className="font-semibold tabular-nums text-blue-600 dark:text-blue-400">
            {onTrip.toLocaleString()}
          </span>
        </div>
      </div>
    </div>
  )
}

function MapResizer() {
  const map = useMap()
  useEffect(() => {
    const t = setTimeout(() => map.invalidateSize(), 100)
    return () => clearTimeout(t)
  }, [map])
  return null
}

const POLL_INTERVAL = LIVE_POLL_INTERVAL

export default function ConnectionsPage() {
  const [filters, setFilters] = useState<MapFilters>(DEFAULT_MAP_FILTERS)
  const [idFilter, setIdFilter] = useState('')

  const toggleFilter = useCallback((key: MapFilterKey) => {
    setFilters((prev) => ({ ...prev, [key]: !prev[key] }))
  }, [])

  const { data, isLoading, isError, dataUpdatedAt } = useLiveDrivers()

  const drivers = data?.drivers ?? []
  const driversWithLocation = drivers.filter(
    (d) => d.lat != null && d.lng != null,
  )

  const anyCategoryFilterActive = Object.values(filters).some(Boolean)
  const idFilterActive = idFilter.trim().length > 0
  const mapReady = anyCategoryFilterActive || idFilterActive

  const filteredDrivers = useMemo(() => {
    let list = driversWithLocation

    if (anyCategoryFilterActive) {
      list = list.filter((d) => driverMatchesFilters(d, filters))
    }

    if (idFilterActive) {
      const q = idFilter.trim()
      const asNumber = Number(q)
      if (q !== '' && Number.isInteger(asNumber) && String(asNumber) === q) {
        list = list.filter((d) => d.provider_id === asNumber)
      } else {
        list = list.filter((d) => d.mongo_id?.toLowerCase() === q.toLowerCase())
      }
    }

    if (!mapReady) return []
    return list
  }, [driversWithLocation, filters, idFilter, idFilterActive, anyCategoryFilterActive, mapReady])

  const categoryCounts = useMemo(
    () => countByMapCategory(driversWithLocation),
    [driversWithLocation],
  )

  const staleSubdivisions = useMemo(
    () => countStaleSubdivisions(driversWithLocation),
    [driversWithLocation],
  )

  const lastUpdate = dataUpdatedAt
    ? new Date(dataUpdatedAt).toLocaleTimeString('es-VE')
    : null

  return (
    <div className="flex h-full flex-col gap-4 p-4">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-xl font-semibold text-gray-900 dark:text-gray-100">
            Conexiones Live
          </h1>
          <p className="text-sm text-muted-foreground">
            Posición y estado en tiempo real
            {lastUpdate && ` · última actualización ${lastUpdate}`}
          </p>
        </div>
        <div className="flex items-center gap-3">
          {isLoading && (
            <span className="animate-pulse text-xs text-blue-500">
              Actualizando…
            </span>
          )}
          {!isLoading && <RefreshCountdown intervalMs={POLL_INTERVAL} />}
        </div>
      </div>

      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <KpiCard
          value={categoryCounts.waiting_trip}
          label="Esperando viaje"
          color="text-green-600 dark:text-green-400"
        />
        <KpiCard
          value={categoryCounts.on_trip}
          label="En viaje"
          color="text-blue-600 dark:text-blue-400"
        />
        <StaleKpiCard
          total={categoryCounts.stale}
          waitingTrip={staleSubdivisions.stale_waiting_trip}
          onTrip={staleSubdivisions.stale_on_trip}
        />
        <KpiCard
          value={categoryCounts.disconnected}
          label="No conectado"
          color="text-gray-700 dark:text-gray-300"
        />
      </div>

      {driversWithLocation.length > 0 && (
        <MapFiltersBar
          filters={filters}
          counts={categoryCounts}
          onToggle={toggleFilter}
          idFilter={idFilter}
          onIdFilterChange={setIdFilter}
        />
      )}

      {isError && (
        <div className="rounded-lg border border-red-200 bg-red-50 p-4 text-sm text-red-700 dark:border-red-800 dark:bg-red-900/20 dark:text-red-300">
          No se pudo conectar al servidor. El tracker podría no estar corriendo
          aún.
        </div>
      )}

      {!isLoading && !isError && driversWithLocation.length === 0 && (
        <div className="rounded-lg border bg-card p-8 text-center text-muted-foreground">
          <p className="mb-3 text-4xl">🗺</p>
          <p className="font-medium">Sin conductores activos en el mapa</p>
          <p className="mt-1 text-sm">
            {drivers.length > 0
              ? `${drivers.length} conductor(es) activo(s) sin ubicación disponible.`
              : 'El servicio tracker puede no estar corriendo aún.'}
          </p>
        </div>
      )}

      {!isLoading && !isError && driversWithLocation.length > 0 && !mapReady && (
        <div className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm text-amber-800 dark:border-amber-800 dark:bg-amber-900/20 dark:text-amber-300">
          Activa al menos un filtro de estado o busca por ID de conductor.
        </div>
      )}

      {!isLoading && !isError && driversWithLocation.length > 0 && mapReady && filteredDrivers.length === 0 && (
        <div className="rounded-lg border bg-card p-6 text-center text-muted-foreground">
          <p className="font-medium">Ningún conductor coincide con los filtros activos</p>
          <p className="mt-1 text-sm">Prueba otro ID o activa más categorías de estado.</p>
        </div>
      )}

      {driversWithLocation.length > 0 && mapReady && filteredDrivers.length > 0 && (
        <div
          className="flex-1 overflow-hidden rounded-xl border shadow-sm"
          style={{ minHeight: '400px' }}
        >
          <MapContainer
            center={VENEZUELA_CENTER}
            zoom={DEFAULT_ZOOM}
            style={{ height: '100%', width: '100%' }}
          >
            <MapResizer />
            <TileLayer
              attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>'
              url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png"
            />
            {filteredDrivers.map((driver) => (
              <CircleMarker
                key={driver.provider_id}
                center={[driver.lat!, driver.lng!]}
                radius={CIRCLE_RADIUS}
                pathOptions={{
                  fillColor: circleColorForDriver(driver),
                  fillOpacity: driver.is_stale ? 0.85 : 0.9,
                  color: '#ffffff',
                  weight: 2,
                  opacity: 1,
                }}
              >
                <Popup minWidth={240} maxWidth={300}>
                  <DriverPopup driver={driver} />
                </Popup>
              </CircleMarker>
            ))}
          </MapContainer>
        </div>
      )}

      {driversWithLocation.length > 0 && (
        <div className="flex flex-wrap gap-4 text-xs text-muted-foreground">
          <span className="flex items-center gap-1">
            <span className="h-2 w-2 rounded-full bg-green-500" /> Esperando viaje
          </span>
          <span className="flex items-center gap-1">
            <span className="h-2 w-2 rounded-full bg-blue-500" /> En viaje
          </span>
          <span className="flex items-center gap-1">
            <span className="h-2 w-2 rounded-full bg-red-500" /> Sin señal &gt;5min
          </span>
          <span className="flex items-center gap-1">
            <span className="h-2 w-2 rounded-full bg-gray-400" /> No conectado
          </span>
          <span className="ml-auto">
            {filteredDrivers.length} visibles de {driversWithLocation.length} en mapa
          </span>
        </div>
      )}
    </div>
  )
}
