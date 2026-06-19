import { Filter, RotateCcw, SlidersHorizontal, UserCheck, UserX, Radio, Car } from 'lucide-react'
import { Button } from '../ui/button'
import { Input } from '../ui/input'
import { Select } from '../ui/select'
import { Badge } from '../ui/badge'
import { cn } from '../../lib/utils'
import {
  type SegmentFilters,
  type ProbPreset,
  type ActivityStatus,
  SHIFT_OPTIONS,
  STATUS_OPTIONS,
  STUDY_FILTER_OPTIONS,
  formatCityLabel,
  presetsForGoal,
  applyProbPreset,
  applyCampaignGoal,
  activeFilterLabels,
  probRangeLabel,
} from '../../features/push-notifications/segmentation'
import { formatHour12 } from '../../lib/formatHour'

function ToggleChip({
  active,
  onClick,
  label,
  hint,
}: {
  active: boolean
  onClick: () => void
  label: string
  hint?: string
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      className={cn(
        'rounded-full px-2.5 py-1 text-xs font-medium border transition-colors',
        active
          ? 'bg-primary text-primary-foreground border-primary'
          : 'bg-background text-muted-foreground border-border hover:border-primary/40 hover:text-foreground',
      )}
    >
      {label}
      {hint && <span className="opacity-70 ml-1">({hint})</span>}
    </button>
  )
}

function toggleInList<T>(list: T[], value: T): T[] {
  return list.includes(value) ? list.filter(v => v !== value) : [...list, value]
}

function CitySelect({
  filters,
  onChange,
  cityOptions,
}: {
  filters: SegmentFilters
  onChange: (filters: SegmentFilters) => void
  cityOptions: string[]
}) {
  return (
    <div>
      <p className="text-xs font-medium text-muted-foreground mb-1.5">Ciudad</p>
      <Select
        value={filters.cities.length === 1 ? filters.cities[0] : ''}
        onChange={e => {
          const v = e.target.value
          onChange({ ...filters, cities: v ? [v] : [] })
        }}
        className="h-8 text-xs"
      >
        <option value="">Todas las ciudades</option>
        {cityOptions.map(city => (
          <option key={city} value={city}>{formatCityLabel(city)}</option>
        ))}
      </Select>
      {cityOptions.length === 0 && (
        <p className="text-[10px] text-muted-foreground mt-1">Sin ciudades en los datos cargados</p>
      )}
    </div>
  )
}

export interface DriverFilterFormProps {
  filters: SegmentFilters
  onChange: (filters: SegmentFilters) => void
  onReset: () => void
  /** push: fecha/hora editables; dashboard: hora viene del gráfico */
  variant?: 'push' | 'dashboard'
  chartHour?: number
  cityOptions?: string[]
}

export function DriverFilterForm({
  filters,
  onChange,
  onReset,
  variant = 'push',
  chartHour,
  cityOptions = [],
}: DriverFilterFormProps) {
  const labels = activeFilterLabels(filters)
  const probPresets = presetsForGoal(filters.campaignGoal)
  const isReactivate = filters.campaignGoal === 'reactivate'
  const setPreset = (preset: ProbPreset) => onChange(applyProbPreset(filters, preset))
  const isDashboard = variant === 'dashboard'

  return (
    <div className="space-y-4">
      {!isDashboard && (
        <div>
          <p className="text-xs font-medium text-muted-foreground mb-2">Objetivo</p>
          <div className="grid grid-cols-2 gap-2">
            <button
              type="button"
              onClick={() => onChange(applyCampaignGoal(filters, 'reactivate'))}
              className={cn(
                'rounded-lg border p-2.5 text-left transition-colors',
                isReactivate ? 'border-primary bg-primary/5' : 'border-border hover:border-primary/30',
              )}
            >
              <div className="flex items-center gap-2 text-xs font-medium">
                <UserX className="w-3.5 h-3.5 text-amber-400" />
                Baja prob.
              </div>
              <p className="text-[10px] text-muted-foreground mt-0.5">Reactivar conductores</p>
            </button>
            <button
              type="button"
              onClick={() => onChange(applyCampaignGoal(filters, 'high_connectivity'))}
              className={cn(
                'rounded-lg border p-2.5 text-left transition-colors',
                !isReactivate ? 'border-primary bg-primary/5' : 'border-border hover:border-primary/30',
              )}
            >
              <div className="flex items-center gap-2 text-xs font-medium">
                <UserCheck className="w-3.5 h-3.5 text-emerald-400" />
                Alta prob.
              </div>
              <p className="text-[10px] text-muted-foreground mt-0.5">Alta conectividad</p>
            </button>
          </div>
        </div>
      )}

      {variant === 'push' ? (
        <div>
          <p className="text-xs font-medium text-muted-foreground mb-2 flex items-center gap-1.5">
            <Filter className="w-3 h-3" /> Ventana de tiempo
          </p>
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="text-xs text-muted-foreground mb-1.5 block">Fecha</label>
              <input
                type="date"
                value={filters.date}
                onChange={e => onChange({ ...filters, date: e.target.value })}
                className="h-9 w-full rounded-md border border-input bg-background px-3 text-sm focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
              />
            </div>
            <div>
              <label className="text-xs text-muted-foreground mb-1.5 block">Hora objetivo</label>
              <Select
                value={String(filters.targetHour)}
                onChange={e => onChange({ ...filters, targetHour: Number(e.target.value) })}
              >
                {Array.from({ length: 24 }, (_, h) => (
                  <option key={h} value={h}>{formatHour12(h)}</option>
                ))}
              </Select>
            </div>
          </div>
        </div>
      ) : (
        <div className="rounded-md border border-border bg-muted/30 px-3 py-2 text-xs text-muted-foreground">
          Hora de filtro: <span className="font-mono font-semibold text-foreground">{formatHour12(chartHour ?? filters.targetHour)}</span>
          <span className="block mt-0.5 text-[10px]">Selecciona otra hora en el gráfico «Conectividad por hora»</span>
        </div>
      )}

      {isDashboard && (
        <CitySelect filters={filters} onChange={onChange} cityOptions={cityOptions} />
      )}

      {!isDashboard && (
        <div>
          <p className="text-xs font-medium text-muted-foreground mb-2 flex items-center gap-1.5">
            <SlidersHorizontal className="w-3 h-3" />
            Probabilidad — {probRangeLabel(filters)}
          </p>
          <div className="flex flex-wrap gap-1.5 mb-2">
            {probPresets.map(p => (
              <ToggleChip
                key={p.value}
                active={filters.probPreset === p.value}
                onClick={() => setPreset(p.value)}
                label={p.label}
              />
            ))}
          </div>
          {filters.probPreset === 'custom' && (
            <div className="grid grid-cols-2 gap-2">
              <div>
                <label className="text-xs text-muted-foreground mb-1 block">
                  {isReactivate ? 'Mín. (suelo)' : 'Mín.'}
                </label>
                <Input
                  type="number"
                  min={0}
                  max={1}
                  step={0.05}
                  value={filters.minProb}
                  onChange={e => onChange({ ...filters, probPreset: 'custom', minProb: Number(e.target.value) })}
                  className="h-8 text-xs"
                />
              </div>
              <div>
                <label className="text-xs text-muted-foreground mb-1 block">
                  {isReactivate ? 'Máx. (techo)' : 'Máx.'}
                </label>
                <Input
                  type="number"
                  min={0}
                  max={1}
                  step={0.05}
                  value={filters.maxProb}
                  onChange={e => onChange({ ...filters, probPreset: 'custom', maxProb: Number(e.target.value) })}
                  className="h-8 text-xs"
                />
              </div>
            </div>
          )}
        </div>
      )}

      <div>
        <p className="text-xs font-medium text-muted-foreground mb-1.5">Turno habitual</p>
        <div className="flex flex-wrap gap-1.5">
          {SHIFT_OPTIONS.map(opt => (
            <ToggleChip
              key={opt.value}
              active={filters.shiftBlocks.includes(opt.value)}
              onClick={() =>
                onChange({ ...filters, shiftBlocks: toggleInList(filters.shiftBlocks, opt.value) })
              }
              label={opt.label}
              hint={opt.hint}
            />
          ))}
        </div>
      </div>

      <div>
        <p className="text-xs font-medium text-muted-foreground mb-1.5">Estado de actividad</p>
        <div className="flex flex-wrap gap-1.5">
          {STATUS_OPTIONS.map(opt => (
            <ToggleChip
              key={opt.value}
              active={filters.activityStatuses.includes(opt.value)}
              onClick={() =>
                onChange({
                  ...filters,
                  activityStatuses: toggleInList(filters.activityStatuses, opt.value as ActivityStatus),
                })
              }
              label={opt.label}
            />
          ))}
        </div>
      </div>

      {!isDashboard && cityOptions.length > 0 && (
        <div>
          <p className="text-xs font-medium text-muted-foreground mb-1.5">Ciudad</p>
          <div className="flex flex-wrap gap-1.5">
            {cityOptions.map(city => (
              <ToggleChip
                key={city}
                active={filters.cities.some(c => c.toLowerCase() === city.toLowerCase())}
                onClick={() => {
                  const isActive = filters.cities.some(c => c.toLowerCase() === city.toLowerCase())
                  onChange({
                    ...filters,
                    cities: isActive
                      ? filters.cities.filter(c => c.toLowerCase() !== city.toLowerCase())
                      : [...filters.cities, city],
                  })
                }}
                label={formatCityLabel(city)}
              />
            ))}
          </div>
        </div>
      )}

      <div>
        <p className="text-xs font-medium text-muted-foreground mb-1.5">En estudio</p>
        <div className="flex flex-wrap gap-1.5">
          {STUDY_FILTER_OPTIONS.map(opt => (
            <ToggleChip
              key={opt.value}
              active={filters.studyFilter === opt.value}
              onClick={() => onChange({ ...filters, studyFilter: opt.value })}
              label={opt.label}
            />
          ))}
        </div>
      </div>

      {!isDashboard && (
        <div>
          <p className="text-xs font-medium text-muted-foreground mb-1.5 flex items-center gap-1.5">
            <Car className="w-3 h-3" />
            Carro asignado
          </p>
          <div className="rounded-lg border border-border bg-muted/20 p-3">
            <label className="flex items-center gap-2 text-xs cursor-pointer">
              <input
                type="checkbox"
                checked={filters.requireCarAssigned}
                onChange={e => onChange({ ...filters, requireCarAssigned: e.target.checked })}
                className="rounded border-input"
              />
              Solo con carro asignado
              <span className="text-[10px] text-muted-foreground">(status 1 en car_rentals)</span>
            </label>
          </div>
        </div>
      )}

      {!isDashboard && (
        <div>
          <p className="text-xs font-medium text-muted-foreground mb-1.5 flex items-center gap-1.5">
            <Radio className="w-3 h-3" />
            Estado live (ahora)
          </p>
          <div className="space-y-2 rounded-lg border border-border bg-muted/20 p-3">
            <label className="flex items-center gap-2 text-xs cursor-pointer">
              <input
                type="checkbox"
                checked={filters.excludeLiveConnected}
                onChange={e => onChange({ ...filters, excludeLiveConnected: e.target.checked })}
                className="rounded border-input"
              />
              Excluir conectados ahora
              <span className="text-[10px] text-muted-foreground">(is_active = 1 · tracker)</span>
            </label>
            <label className="flex items-center gap-2 text-xs cursor-pointer">
              <input
                type="checkbox"
                checked={filters.excludeLiveDisconnected}
                onChange={e => onChange({ ...filters, excludeLiveDisconnected: e.target.checked })}
                className="rounded border-input"
              />
              Excluir desconectados ahora
              <span className="text-[10px] text-muted-foreground">(offline o sin señal en tracker)</span>
            </label>
          </div>
        </div>
      )}

      <div>
        <p className="text-xs font-medium text-muted-foreground mb-1.5">Avanzado</p>
        <div className="space-y-2 rounded-lg border border-border bg-muted/20 p-3">
          <label className="flex items-center gap-2 text-xs cursor-pointer">
            <input
              type="checkbox"
              checked={filters.requireMongoId}
              onChange={e => onChange({ ...filters, requireMongoId: e.target.checked })}
              className="rounded border-input"
            />
            Solo con mongo_id
          </label>
          <label className="flex items-center gap-2 text-xs cursor-pointer">
            <input
              type="checkbox"
              checked={filters.peakHourMatch}
              onChange={e => onChange({ ...filters, peakHourMatch: e.target.checked })}
              className="rounded border-input"
            />
            Hora pico = hora seleccionada
          </label>
          <div className="grid grid-cols-2 gap-2 pt-1">
            <div>
              <label className="text-[10px] text-muted-foreground mb-1 block">Mín. horas activas/día</label>
              <Input
                type="number"
                min={0}
                max={24}
                step={1}
                value={filters.minActiveHours}
                onChange={e => onChange({ ...filters, minActiveHours: Number(e.target.value) })}
                className="h-8 text-xs"
              />
            </div>
            <div>
              <label className="text-[10px] text-muted-foreground mb-1 block">Umbral hora activa</label>
              <Input
                type="number"
                min={0}
                max={1}
                step={0.05}
                value={filters.minActiveHourProb}
                onChange={e => onChange({ ...filters, minActiveHourProb: Number(e.target.value) })}
                className="h-8 text-xs"
              />
            </div>
          </div>
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-1.5 pt-1 border-t border-border">
        {labels.map(l => (
          <Badge key={l} variant="secondary" className="text-[10px]">{l}</Badge>
        ))}
        <Button variant="ghost" size="sm" className="h-7 text-xs gap-1 ml-auto" onClick={onReset}>
          <RotateCcw className="w-3 h-3" /> Restablecer
        </Button>
      </div>
    </div>
  )
}
