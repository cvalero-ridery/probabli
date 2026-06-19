import { useEffect, useRef } from 'react'
import { Filter } from 'lucide-react'
import { Button } from '../ui/button'
import { Badge } from '../ui/badge'
import { cn } from '../../lib/utils'
import { DriverFilterForm } from './DriverFilterForm'
import type { SegmentFilters } from '../../features/push-notifications/segmentation'
import { countActiveSegmentFilters } from '../../features/push-notifications/segmentation'

interface Props {
  filters: SegmentFilters
  onChange: (filters: SegmentFilters) => void
  onReset: () => void
  matched: number
  total: number
  chartHour: number
  cityOptions?: string[]
  open: boolean
  onOpenChange: (open: boolean) => void
}

export function DriverFilterMenu({
  filters,
  onChange,
  onReset,
  matched,
  total,
  chartHour,
  cityOptions,
  open,
  onOpenChange,
}: Props) {
  const ref = useRef<HTMLDivElement>(null)
  const activeCount = countActiveSegmentFilters(filters, chartHour)

  useEffect(() => {
    if (!open) return
    const onPointerDown = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) {
        onOpenChange(false)
      }
    }
    document.addEventListener('mousedown', onPointerDown)
    return () => document.removeEventListener('mousedown', onPointerDown)
  }, [open, onOpenChange])

  return (
    <div className="relative" ref={ref}>
      <Button
        variant="outline"
        size="sm"
        className={cn('h-8 text-xs gap-1.5', activeCount > 0 && 'border-primary text-primary')}
        onClick={() => onOpenChange(!open)}
      >
        <Filter className="w-3 h-3" />
        Filtros
        {activeCount > 0 && (
          <Badge variant="default" className="h-4 px-1.5 text-[10px] min-w-4">{activeCount}</Badge>
        )}
      </Button>

      {open && (
        <div className="absolute right-0 top-full mt-1 z-50 w-[min(calc(100vw-2rem),22rem)] rounded-lg border border-border bg-card shadow-lg">
          <div className="px-3 py-2.5 border-b border-border flex items-center justify-between">
            <p className="text-xs font-semibold">Segmentación</p>
            <span className="text-[10px] text-muted-foreground font-mono">
              {matched} / {total}
            </span>
          </div>
          <div className="p-3 max-h-[min(70vh,32rem)] overflow-y-auto">
            <DriverFilterForm
              filters={filters}
              onChange={onChange}
              onReset={onReset}
              variant="dashboard"
              chartHour={chartHour}
              cityOptions={cityOptions}
            />
          </div>
        </div>
      )}
    </div>
  )
}
