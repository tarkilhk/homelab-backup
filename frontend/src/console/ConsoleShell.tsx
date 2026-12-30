import { useRef, useState, type PropsWithChildren } from 'react'
import { Link, NavLink, Outlet } from 'react-router-dom'
import { DatabaseBackup, History, Menu, Moon, Server, Settings, Sun, X } from 'lucide-react'
import { useQuery } from '@tanstack/react-query'
import { Toaster } from 'sonner'
import { consoleApi } from './api'
import { applyTheme, getResolvedTheme, STORAGE_KEYS } from '../lib/theme'
import './console.css'

function WorkerSummary({ onNavigate }: { onNavigate?: () => void }) {
  const { data: overview } = useQuery({
    queryKey: ['console', 'services'],
    queryFn: consoleApi.listServices,
    staleTime: 10_000,
  })
  const { data: session } = useQuery({
    queryKey: ['console', 'session'],
    queryFn: consoleApi.getSession,
    staleTime: 60_000,
  })
  const [dark, setDark] = useState(() => getResolvedTheme() === 'dark')

  function toggleTheme() {
    const next = dark ? 'light' : 'dark'
    try {
      localStorage.setItem(STORAGE_KEYS.theme, next)
    } catch {
      // ignore storage restrictions
    }
    applyTheme(next)
    setDark(next === 'dark')
  }

  return (
    <>
      <div>
        <Link to="/" className="hb-brand" onClick={onNavigate}>
          <DatabaseBackup size={22} aria-hidden className="text-teal-300 shrink-0" />
          <span>Homelab Backup</span>
        </Link>
        <nav aria-label="Primary" className="space-y-1 pt-2">
          <NavLink to="/" end className="hb-nav-link" onClick={onNavigate}>
            <Server size={17} aria-hidden />
            <span>Services</span>
          </NavLink>
          <NavLink to="/activity" className="hb-nav-link" onClick={onNavigate}>
            <History size={17} aria-hidden />
            <span>Activity</span>
          </NavLink>
          <NavLink to="/settings" className="hb-nav-link" onClick={onNavigate}>
            <Settings size={17} aria-hidden />
            <span>Settings</span>
          </NavLink>
        </nav>
      </div>

      <div className="hb-rail-footer">
        {overview && overview.workers.length > 0 && (
          <div className="space-y-1.5">
            <p className="text-[11px] font-semibold uppercase tracking-[0.08em] opacity-75">
              Workers
            </p>
            <ul className="space-y-1">
              {overview.workers.map((w) => {
                const dotClass =
                  w.status === 'online'
                    ? 'text-emerald-300'
                    : w.status === 'catalog_mismatch'
                      ? 'text-rose-300'
                      : 'text-amber-300'
                const label =
                  w.status === 'online'
                    ? 'Online'
                    : w.status === 'catalog_mismatch'
                      ? 'Mismatch'
                      : w.status === 'never_reported'
                        ? 'Never reported'
                        : 'Offline'
                return (
                  <li key={w.worker_id} className="flex items-center justify-between gap-2">
                    <span className="truncate text-white/90">{w.display_name}</span>
                    <span className={`inline-flex items-center gap-1.5 text-xs ${dotClass}`}>
                      <span className="hb-dot" aria-hidden />
                      {label}
                    </span>
                  </li>
                )
              })}
            </ul>
          </div>
        )}

        <div className="flex items-center justify-between gap-2">
          <span className="text-xs">
            {session?.role === 'viewer' ? 'Viewer · Read-only' : 'Operator'}
          </span>
          <button
            type="button"
            className="hb-btn hb-btn-rail"
            onClick={toggleTheme}
            aria-label={dark ? 'Switch to light theme' : 'Switch to dark theme'}
          >
            {dark ? <Sun size={15} aria-hidden /> : <Moon size={15} aria-hidden />}
            <span>{dark ? 'Light' : 'Dark'}</span>
          </button>
        </div>
      </div>
    </>
  )
}

export default function ConsoleShell({ children }: PropsWithChildren) {
  const drawer = useRef<HTMLDialogElement>(null)
  const close = () => drawer.current?.close()

  return (
    <div className="hb-shell">
      <aside className="hb-rail">
        <WorkerSummary />
      </aside>

      <dialog
        ref={drawer}
        aria-label="Navigation"
        className="hb-drawer"
        onClick={(e) => {
          if (e.target === drawer.current) close()
        }}
      >
        <div className="flex h-full flex-col justify-between p-4">
          <button
            type="button"
            aria-label="Close navigation"
            className="self-end p-2 text-white"
            onClick={close}
          >
            <X size={20} aria-hidden />
          </button>
          <div className="flex flex-1 flex-col justify-between">
            <WorkerSummary onNavigate={close} />
          </div>
        </div>
      </dialog>

      <div className="flex min-w-0 flex-col">
        <header className="hb-mobile-bar">
          <div className="flex items-center gap-1">
            <button
              type="button"
              aria-label="Toggle navigation"
              aria-haspopup="dialog"
              className="p-2.5 text-white"
              onClick={() => drawer.current?.showModal()}
            >
              <Menu size={20} aria-hidden />
            </button>
            <Link to="/" className="font-semibold tracking-tight text-white no-underline">
              Homelab Backup
            </Link>
          </div>
        </header>

        <main className="hb-main">{children}</main>
      </div>

      <Toaster richColors position="top-right" />
    </div>
  )
}

export function ConsoleLayout() {
  return (
    <ConsoleShell>
      <Outlet />
    </ConsoleShell>
  )
}
