import { useLayoutEffect, useSyncExternalStore, type PropsWithChildren } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import { sessionSignal } from '../api/client'
import { consoleSessionSignal } from '../console/api'
import { Button } from './ui/button'

function subscribe(onExpiry: () => void) {
  sessionSignal.addEventListener('abort', onExpiry)
  consoleSessionSignal.addEventListener('abort', onExpiry)
  return () => {
    sessionSignal.removeEventListener('abort', onExpiry)
    consoleSessionSignal.removeEventListener('abort', onExpiry)
  }
}

export function SessionBoundary({ children }: PropsWithChildren) {
  const client = useQueryClient()
  const expired = useSyncExternalStore(
    subscribe,
    () => sessionSignal.aborted || consoleSessionSignal.aborted,
  )

  useLayoutEffect(() => {
    if (expired) {
      client.clear()
      toast.dismiss()
    }
  }, [client, expired])

  if (!expired) return children
  return (
    <main className="min-h-screen grid place-items-center p-6">
      <section role="alert" className="max-w-md space-y-4 rounded-xl border p-6 surface-card">
        <h1 className="text-2xl font-semibold">Session expired</h1>
        <p>Sign in again to view your backups. An operation you started may still be running.</p>
        <p>Check Runs before starting another backup.</p>
        <Button asChild><a href="/">Sign in again</a></Button>
      </section>
    </main>
  )
}
