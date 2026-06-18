type Status = 'active' | 'drifting' | 'inactive'

const STATUS_ALIASES: Record<string, Status> = {
  active: 'active',
  drifting: 'drifting',
  inactive: 'inactive',
  activo: 'active',
  derivando: 'drifting',
  inactivo: 'inactive',
}

const config: Record<Status, { label: string; cls: string }> = {
  active:   { label: 'Active',   cls: 'bg-green-100 text-green-800' },
  drifting: { label: 'Drifting', cls: 'bg-yellow-100 text-yellow-800' },
  inactive: { label: 'Inactive', cls: 'bg-red-100 text-red-800' },
}

function normalizeStatus(status: string): Status {
  return STATUS_ALIASES[status.trim().toLowerCase()] ?? 'inactive'
}

export function ActivityBadge({ status }: { status: string }) {
  const { label, cls } = config[normalizeStatus(status)]
  return (
    <span className={`inline-flex items-center px-2 py-0.5 rounded text-xs font-medium ${cls}`}>
      {label}
    </span>
  )
}
