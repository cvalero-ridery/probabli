function probToColor(p: number): string {
  if (p < 0.1) return '#f8fafc'
  if (p < 0.3) return '#bfdbfe'
  if (p < 0.5) return '#60a5fa'
  if (p < 0.7) return '#2563eb'
  if (p < 0.9) return '#1d4ed8'
  return '#1e3a8a'
}

function probToTextColor(p: number): string {
  return p >= 0.5 ? '#ffffff' : '#1e293b'
}

const SIZE_CLASS = {
  xs: 'w-6 h-5 text-[9px]',
  sm: 'w-8 h-7 text-xs',
  md: 'w-10 h-9 text-xs',
  fluid: 'w-full h-7 text-[10px] min-w-0',
} as const

export function ProbabilityCell({
  probability,
  size = 'md',
  className,
}: {
  probability: number
  size?: keyof typeof SIZE_CLASS
  className?: string
}) {
  const bg = probToColor(probability)
  const color = probToTextColor(probability)
  const sz = SIZE_CLASS[size]
  return (
    <div
      className={`${sz} flex items-center justify-center rounded cursor-default ${className ?? ''}`}
      style={{ backgroundColor: bg, color }}
      title={`${(probability * 100).toFixed(1)}%`}
    >
      {probability > 0.05 ? `${Math.round(probability * 100)}` : ''}
    </div>
  )
}
