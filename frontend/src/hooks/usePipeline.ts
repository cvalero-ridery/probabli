import { useCallback, useEffect, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { api } from '../services/api'

const POLL_MS = 2000

export function usePipelineRefresh(date: string) {
  const queryClient = useQueryClient()
  const [running, setRunning] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null)

  const stopPolling = useCallback(() => {
    if (pollRef.current) {
      clearInterval(pollRef.current)
      pollRef.current = null
    }
  }, [])

  const refreshData = useCallback(async () => {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ['predictions', date] }),
      queryClient.invalidateQueries({ queryKey: ['summary', date] }),
      queryClient.invalidateQueries({ queryKey: ['drivers', date] }),
    ])
  }, [queryClient, date])

  const pollStatus = useCallback(async () => {
    try {
      const status = await api.getPipelineStatus()
      if (!status.running) {
        stopPolling()
        setRunning(false)
        if (status.error) {
          setError(status.error)
        } else {
          setError(null)
          await refreshData()
        }
      }
    } catch (e) {
      stopPolling()
      setRunning(false)
      setError(e instanceof Error ? e.message : 'Error al consultar el pipeline')
    }
  }, [stopPolling, refreshData])

  const startRefresh = useCallback(async () => {
    if (running) return
    setError(null)
    setRunning(true)
    try {
      await api.runPipeline()
      stopPolling()
      pollRef.current = setInterval(pollStatus, POLL_MS)
      await pollStatus()
    } catch (e) {
      setRunning(false)
      const msg = e instanceof Error ? e.message : 'No se pudo iniciar el pipeline'
      if (msg.includes('409')) {
        setRunning(true)
        pollRef.current = setInterval(pollStatus, POLL_MS)
      } else {
        setError(msg)
      }
    }
  }, [running, pollStatus, stopPolling])

  useEffect(() => () => stopPolling(), [stopPolling])

  return { running, error, startRefresh }
}
