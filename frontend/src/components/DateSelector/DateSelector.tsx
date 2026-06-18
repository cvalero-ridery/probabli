function formatDate(d: Date) {
  return d.toISOString().split('T')[0]
}

function addDays(d: Date, n: number) {
  const r = new Date(d)
  r.setDate(r.getDate() + n)
  return r
}

const DAY_NAMES = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat']

interface Props {
  value: string
  onChange: (date: string) => void
}

export function DateSelector({ value, onChange }: Props) {
  const today = new Date()
  const dates = Array.from({ length: 5 }, (_, i) => addDays(today, i))

  return (
    <div className="flex gap-1">
      {dates.map(d => {
        const iso = formatDate(d)
        const active = iso === value
        return (
          <button
            key={iso}
            onClick={() => onChange(iso)}
            className={`px-3 py-1.5 rounded text-sm font-medium transition-colors ${
              active
                ? 'bg-blue-600 text-white'
                : 'bg-slate-100 text-slate-600 hover:bg-slate-200'
            }`}
          >
            <div>{DAY_NAMES[d.getDay()]}</div>
            <div className="text-xs opacity-75">{d.getDate()}</div>
          </button>
        )
      })}
    </div>
  )
}
