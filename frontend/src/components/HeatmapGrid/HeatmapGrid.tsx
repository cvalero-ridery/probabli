import { ProbabilityCell } from '../ProbabilityCell/ProbabilityCell'
import { formatHour12Short } from '../../lib/formatHour'
import { cn } from '../../lib/utils'

export interface HeatmapRow {
  label: string
  values: number[]
}

interface Props {
  rows: HeatmapRow[]
  highlightHour?: number
  highlightRow?: number
  highlightColumn?: number
  orientation?: 'horizontal' | 'vertical'
  cellSize?: 'xs' | 'sm' | 'md' | 'fluid'
  compact?: boolean
  onRowClick?: (index: number) => void
  onColumnClick?: (index: number) => void
}

const HOURS = Array.from({ length: 24 }, (_, i) => i)

export function HeatmapGrid({
  rows,
  highlightHour,
  highlightRow,
  highlightColumn,
  orientation = 'horizontal',
  cellSize = 'sm',
  compact = false,
  onRowClick,
  onColumnClick,
}: Props) {
  if (orientation === 'vertical') {
    const dayLabels = rows.map(r => r.label)
    const hourRows = HOURS.map(h => ({
      hour: h,
      label: formatHour12Short(h),
      values: rows.map(r => r.values[h] ?? 0),
    }))

    const fluid = cellSize === 'fluid'
    const hourLabelStep = compact ? 2 : 1

    return (
      <div className={cn('w-full', fluid && 'min-w-[13rem]')}>
        <div className={cn('flex items-end gap-1 mb-1.5', fluid ? 'pl-10' : 'pl-9')}>
          {dayLabels.map((label, i) => (
            <button
              key={label}
              type="button"
              onClick={() => onColumnClick?.(i)}
              className={cn(
                'text-center font-medium leading-tight',
                fluid ? 'flex-1 min-w-0 text-[10px]' : 'w-6 text-[9px]',
                onColumnClick && 'cursor-pointer hover:text-foreground',
                i === highlightColumn ? 'text-primary font-bold' : 'text-muted-foreground',
              )}
            >
              <span className="block whitespace-nowrap">{label.split(' ')[0]}</span>
              <span className={cn('block opacity-75', fluid ? 'text-[9px]' : 'text-[8px]')}>
                {label.split(' ')[1]}
              </span>
            </button>
          ))}
        </div>
        {hourRows.map(row => (
          <div
            key={row.hour}
            className={cn(
              'flex items-center gap-1',
              fluid ? 'mb-0.5' : 'mb-px',
              row.hour === highlightHour && 'bg-primary/5 rounded',
            )}
          >
            <div
              className={cn(
                'text-right font-mono shrink-0',
                fluid ? 'w-10 pr-1 text-[10px]' : 'w-9 pr-1 text-[9px]',
                row.hour === highlightHour ? 'font-bold text-primary' : 'text-muted-foreground',
              )}
            >
              {row.hour % hourLabelStep === 0 ? row.label : ''}
            </div>
            {row.values.map((v, col) => (
              <div
                key={col}
                className={cn(
                  'rounded min-w-0',
                  fluid && 'flex-1',
                  col === highlightColumn && 'ring-1 ring-primary/50',
                )}
              >
                <ProbabilityCell probability={v} size={cellSize} />
              </div>
            ))}
          </div>
        ))}
      </div>
    )
  }

  return (
    <div className="overflow-x-auto">
      <div className="inline-block min-w-full">
        <div className="flex items-center gap-0.5 mb-1 pl-28">
          {HOURS.map(h => (
            <div
              key={h}
              className={cn(
                'w-7 sm:w-8 text-center text-[10px] font-mono',
                h === highlightHour ? 'font-bold text-primary' : 'text-muted-foreground',
              )}
            >
              {h % 3 === 0 ? formatHour12Short(h) : ''}
            </div>
          ))}
        </div>
        {rows.map((row, i) => (
          <div
            key={row.label}
            className={cn(
              'flex items-center gap-0.5 mb-0.5 rounded',
              onRowClick && 'cursor-pointer hover:bg-accent/50',
              i === highlightRow && 'bg-primary/5 ring-1 ring-primary/20',
            )}
            onClick={() => onRowClick?.(i)}
          >
            <div className="w-28 text-xs text-muted-foreground truncate pr-2 text-right font-medium">
              {row.label}
            </div>
            {row.values.map((v, h) => (
              <ProbabilityCell key={h} probability={v} size={cellSize} />
            ))}
          </div>
        ))}
      </div>
    </div>
  )
}
