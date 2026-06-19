import { useMemo, useState } from 'react'
import { Send, AlertTriangle, CheckCircle, Bell } from 'lucide-react'
import { usePredictions } from '../../hooks/usePredictions'
import { useLiveDrivers } from '../../hooks/useLiveDrivers'
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from '../../components/ui/card'
import { Button } from '../../components/ui/button'
import { Input } from '../../components/ui/input'
import { Badge } from '../../components/ui/badge'
import { cn } from '../../lib/utils'
import { api } from '../../services/api'
import { SegmentationPanel } from './SegmentationPanel'
import {
  defaultSegmentFilters,
  segmentDrivers,
  getHourProb,
  activeFilterLabels,
  countSendable,
  formatTargetHour,
  getUniqueCities,
  SHIFT_OPTIONS,
  STATUS_OPTIONS,
} from './segmentation'
import {
  PUSH_TITLE_MAX_LEN,
  PUSH_BODY_MAX_LEN,
  isPushMessageValid,
  pushBatchCount,
  pushMessageErrors,
} from '../../lib/pushLimits'

const SHIFT_COLORS: Record<string, string> = {
  Morning: 'bg-amber-500/20 text-amber-400',
  Midday: 'bg-sky-500/20 text-sky-400',
  Afternoon: 'bg-violet-500/20 text-violet-400',
  Night: 'bg-indigo-500/20 text-indigo-400',
  Dawn: 'bg-rose-500/20 text-rose-400',
  Undetermined: 'bg-muted text-muted-foreground',
}

const STATUS_VARIANT: Record<string, 'success' | 'warning' | 'muted'> = {
  active: 'success',
  drifting: 'warning',
  inactive: 'muted',
}

export function PushPage() {
  const today = new Date().toISOString().split('T')[0]
  const [filters, setFilters] = useState(() => defaultSegmentFilters(today, new Date().getHours()))
  const [title, setTitle] = useState('')
  const [body, setBody] = useState('')
  const [sending, setSending] = useState(false)
  const [sent, setSent] = useState<{ count: number; status: number } | null>(null)
  const [showConfirm, setShowConfirm] = useState(false)

  const { data, isLoading, isError } = usePredictions(filters.date, 0)
  const { data: liveData } = useLiveDrivers()
  const allDrivers = data?.drivers ?? []

  const liveByProviderId = useMemo(() => {
    const map = new Map<number, NonNullable<typeof liveData>['drivers'][number]>()
    for (const d of liveData?.drivers ?? []) {
      map.set(d.provider_id, d)
    }
    return map
  }, [liveData?.drivers])

  const cityOptions = useMemo(() => getUniqueCities(allDrivers), [allDrivers])

  const targetDrivers = useMemo(
    () => segmentDrivers(allDrivers, filters, liveByProviderId),
    [allDrivers, filters, liveByProviderId],
  )

  const sendableDrivers = useMemo(
    () => targetDrivers.filter(d => Boolean(d.mongo_id?.trim())),
    [targetDrivers],
  )

  const externalIds = sendableDrivers.map(d => d.mongo_id)
  const filterLabels = activeFilterLabels(filters)
  const sendableCount = countSendable(targetDrivers)
  const messageErrors = pushMessageErrors(title, body)
  const messageValid = isPushMessageValid(title, body)
  const batchCount = pushBatchCount(sendableCount)
  const canSend = sendableCount > 0 && messageValid && !sending

  const handleSend = async () => {
    setSending(true)
    setShowConfirm(false)
    try {
      const result = await api.sendPush({
        external_user_ids: externalIds,
        title,
        body,
        target_date: filters.date,
        target_hour: filters.targetHour,
      })
      setSent({ count: result.sent, status: result.braze_status })
    } catch (e) {
      alert('Error al enviar: ' + String(e))
    } finally {
      setSending(false)
    }
  }

  return (
    <div className="p-6 max-w-4xl space-y-6">
      <div>
        <h1 className="text-xl font-bold flex items-center gap-2">
          <Bell className="w-5 h-5 text-primary" />
          Push Notifications
        </h1>
        <p className="text-sm text-muted-foreground mt-0.5">
          Segmenta conductores con baja probabilidad de conexión para campañas de reactivación, o alta probabilidad para confirmación.
        </p>
      </div>

      {sent && (
        <div className="flex items-center gap-3 p-4 rounded-lg border border-emerald-500/30 bg-emerald-500/10 text-emerald-400">
          <CheckCircle className="w-4 h-4 shrink-0" />
          <div className="flex-1 text-sm">
            <strong>{sent.count}</strong> notificaciones enviadas (Braze: {sent.status})
          </div>
          <Button variant="ghost" size="sm" onClick={() => setSent(null)} className="h-7 text-xs">
            Cerrar
          </Button>
        </div>
      )}

      <SegmentationPanel
        filters={filters}
        onChange={setFilters}
        matched={targetDrivers}
        total={allDrivers.length}
        sendable={sendableCount}
        isLoading={isLoading}
        isError={isError}
        cityOptions={cityOptions}
      />

      <Card>
        <CardHeader className="pb-3">
          <CardTitle className="text-sm font-semibold flex items-center gap-2">
            <span className="w-5 h-5 rounded-full bg-primary/10 text-primary text-xs flex items-center justify-center font-bold">2</span>
            Mensaje
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-3">
          <div>
            <div className="flex items-center justify-between mb-1.5">
              <label className="text-xs text-muted-foreground">Título</label>
              <span
                className={cn(
                  'text-[10px] font-mono tabular-nums',
                  title.trim().length > PUSH_TITLE_MAX_LEN
                    ? 'text-destructive'
                    : 'text-muted-foreground',
                )}
              >
                {title.trim().length}/{PUSH_TITLE_MAX_LEN}
              </span>
            </div>
            <Input
              value={title}
              onChange={e => setTitle(e.target.value.slice(0, PUSH_TITLE_MAX_LEN))}
              maxLength={PUSH_TITLE_MAX_LEN}
              placeholder="¡Te extrañamos! Conéctate hoy"
            />
          </div>
          <div>
            <div className="flex items-center justify-between mb-1.5">
              <label className="text-xs text-muted-foreground">Cuerpo</label>
              <span
                className={cn(
                  'text-[10px] font-mono tabular-nums',
                  body.trim().length > PUSH_BODY_MAX_LEN
                    ? 'text-destructive'
                    : 'text-muted-foreground',
                )}
              >
                {body.trim().length}/{PUSH_BODY_MAX_LEN}
              </span>
            </div>
            <textarea
              value={body}
              onChange={e => setBody(e.target.value.slice(0, PUSH_BODY_MAX_LEN))}
              maxLength={PUSH_BODY_MAX_LEN}
              placeholder="Sabemos que hoy tienes baja probabilidad de conectarte. ¿Te animas a activarte en este horario?"
              rows={3}
              className="flex w-full rounded-md border border-input bg-transparent px-3 py-2 text-sm shadow-sm placeholder:text-muted-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring resize-none"
            />
          </div>
          {messageErrors.length > 0 && (title || body) && (
            <div className="rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs text-destructive space-y-0.5">
              {messageErrors.map(err => (
                <p key={err}>{err}</p>
              ))}
            </div>
          )}
          <p className="text-[10px] text-muted-foreground">
            Braze permite hasta {PUSH_TITLE_MAX_LEN} caracteres en el título y {PUSH_BODY_MAX_LEN} en el cuerpo.
            Los envíos se dividen en lotes de 50 destinatarios.
          </p>
          {(title || body) && (
            <div className="border border-border rounded-lg p-3 bg-muted/30">
              <p className="text-xs text-muted-foreground mb-2">Vista previa</p>
              <div className="bg-card rounded-lg p-3 border border-border shadow-sm">
                <div className="flex items-center gap-2 mb-1">
                  <div className="w-5 h-5 rounded bg-primary flex items-center justify-center">
                    <Bell className="w-3 h-3 text-primary-foreground" />
                  </div>
                  <span className="text-xs font-semibold">{title || 'Título...'}</span>
                </div>
                <p className="text-xs text-muted-foreground pl-7">{body || 'Cuerpo...'}</p>
              </div>
            </div>
          )}
        </CardContent>
      </Card>

      {targetDrivers.length > 0 && (
        <Card>
          <CardHeader className="pb-2">
            <div className="flex items-center justify-between gap-2 flex-wrap">
              <CardTitle className="text-sm font-semibold">
                Audiencia segmentada ({targetDrivers.length})
              </CardTitle>
              {sendableCount === 0 && targetDrivers.length > 0 && (
                <Badge variant="warning">{targetDrivers.length} en segmento, 0 enviables (sin mongo_id)</Badge>
              )}
            </div>
            <CardDescription>Vista previa de los primeros 50 conductores</CardDescription>
          </CardHeader>
          <CardContent className="p-0">
            <div className="max-h-64 overflow-y-auto">
              <table className="w-full text-sm">
                <thead className="border-b border-border sticky top-0 bg-card">
                  <tr className="text-xs text-muted-foreground">
                    <th className="px-4 py-2 text-left font-medium">ID</th>
                    <th className="px-4 py-2 text-left font-medium">Turno</th>
                    <th className="px-4 py-2 text-left font-medium">Estado</th>
                    <th className="px-4 py-2 text-right font-medium">Prob.</th>
                  </tr>
                </thead>
                <tbody>
                  {targetDrivers.slice(0, 50).map(d => {
                    const prob = getHourProb(d, filters.targetHour)
                    const statusLabel = STATUS_OPTIONS.find(s => s.value === d.activity_status)?.label ?? d.activity_status
                    return (
                      <tr key={d.provider_id} className="border-b border-border/50 hover:bg-accent/30">
                        <td className="px-4 py-2 font-mono text-xs">
                          {d.provider_id}
                          {!d.mongo_id && <Badge variant="muted" className="ml-1.5 text-[10px] py-0">sin ID</Badge>}
                        </td>
                        <td className="px-4 py-2">
                          <span className={cn('inline-flex rounded-full px-2 py-0.5 text-[10px] font-medium', SHIFT_COLORS[d.shift_block] ?? SHIFT_COLORS.Undetermined)}>
                            {SHIFT_OPTIONS.find(s => s.value === d.shift_block)?.label ?? d.shift_block}
                          </span>
                        </td>
                        <td className="px-4 py-2">
                          <Badge variant={STATUS_VARIANT[d.activity_status] ?? 'muted'} className="text-[10px]">
                            {statusLabel}
                          </Badge>
                        </td>
                        <td className="px-4 py-2 text-right">
                          <div className="flex items-center justify-end gap-2">
                            <div className="w-14 h-1.5 rounded-full bg-muted overflow-hidden">
                              <div className="h-full bg-primary rounded-full" style={{ width: `${prob * 100}%` }} />
                            </div>
                            <span className="text-xs font-mono font-semibold text-primary w-8">{(prob * 100).toFixed(0)}%</span>
                          </div>
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
              {targetDrivers.length > 50 && (
                <div className="px-4 py-2 text-xs text-muted-foreground text-center border-t border-border">
                  ...y {targetDrivers.length - 50} más
                </div>
              )}
            </div>
          </CardContent>
        </Card>
      )}

      <Button className="w-full gap-2" size="lg" disabled={!canSend} onClick={() => setShowConfirm(true)}>
        {sending ? 'Enviando...' : (
          <>
            <Send className="w-4 h-4" />
            Enviar a {sendableCount} conductores
            {batchCount > 1 && (
              <span className="text-xs opacity-80">({batchCount} lotes)</span>
            )}
          </>
        )}
      </Button>

      {showConfirm && (
        <div className="fixed inset-0 bg-black/60 flex items-center justify-center z-50 p-4">
          <Card className="max-w-md w-full shadow-2xl">
            <CardHeader>
              <div className="flex items-center gap-2 text-amber-400 mb-1">
                <AlertTriangle className="w-4 h-4" />
                <span className="text-xs font-semibold uppercase tracking-wide">Confirmación requerida</span>
              </div>
              <CardTitle>Enviar notificaciones push</CardTitle>
              <CardDescription>
                Estás a punto de enviar{' '}
                <strong className="text-foreground">{sendableCount}</strong>{' '}
                notificaciones ({targetDrivers.length} en segmento). Esta acción no se puede deshacer.
              </CardDescription>
            </CardHeader>
            <CardContent className="space-y-4">
              <div className="rounded-lg border border-border bg-muted/30 p-3 space-y-1.5 text-sm">
                <div className="flex justify-between">
                  <span className="text-muted-foreground">Título</span>
                  <span className="font-medium">{title}</span>
                </div>
                <div className="flex justify-between">
                  <span className="text-muted-foreground">Destinatarios</span>
                  <span className="font-medium">
                    {sendableCount} ({targetDrivers.length} segmentados
                    {batchCount > 1 ? ` · ${batchCount} lotes` : ''})
                  </span>
                </div>
                <div className="flex justify-between">
                  <span className="text-muted-foreground">Ventana</span>
                  <span className="font-medium font-mono">
                    {filters.date} {formatTargetHour(filters.targetHour)}
                  </span>
                </div>
              </div>
              {filterLabels.length > 0 && (
                <div className="flex flex-wrap gap-1">
                  {filterLabels.map(l => (
                    <Badge key={l} variant="secondary" className="text-[10px]">{l}</Badge>
                  ))}
                </div>
              )}
              <div className="flex gap-2">
                <Button variant="outline" className="flex-1" onClick={() => setShowConfirm(false)}>
                  Cancelar
                </Button>
                <Button className="flex-1 gap-2" onClick={handleSend}>
                  <Send className="w-3.5 h-3.5" />
                  Confirmar
                </Button>
              </div>
            </CardContent>
          </Card>
        </div>
      )}
    </div>
  )
}
