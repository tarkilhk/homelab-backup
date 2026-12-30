import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  AlertTriangle,
  CheckCircle2,
  ExternalLink,
  Loader2,
  Mail,
  Monitor,
  Moon,
  RefreshCw,
  Sun,
  WifiOff,
} from 'lucide-react'
import { consoleApi, formatSgtFull, type WorkerView } from './api'
import { applyTheme, STORAGE_KEYS, type ThemeMode } from '../lib/theme'

function readStoredMode(): ThemeMode {
  try {
    const val = localStorage.getItem(STORAGE_KEYS.theme)
    if (val === 'light' || val === 'dark' || val === 'system') return val
  } catch {
    // ignore storage errors
  }
  return 'system'
}

function workerBadge(w: WorkerView) {
  switch (w.status) {
    case 'online':
      return (
        <span className="hb-pill hb-pill-good">
          <span className="hb-dot" aria-hidden />
          Online
        </span>
      )
    case 'catalog_mismatch':
      return (
        <span className="hb-pill hb-pill-danger">
          <AlertTriangle size={12} aria-hidden />
          Catalog mismatch
        </span>
      )
    case 'never_reported':
      return (
        <span className="hb-pill hb-pill-warn">
          <WifiOff size={12} aria-hidden />
          Never reported
        </span>
      )
    default:
      return (
        <span className="hb-pill hb-pill-warn">
          <WifiOff size={12} aria-hidden />
          Offline
        </span>
      )
  }
}

export default function SettingsPage() {
  const queryClient = useQueryClient()
  const [themeMode, setThemeMode] = useState<ThemeMode>(readStoredMode)

  const settingsQuery = useQuery({
    queryKey: ['console', 'settings'],
    queryFn: consoleApi.getSettings,
    refetchInterval: 15_000,
  })

  function chooseTheme(mode: ThemeMode) {
    setThemeMode(mode)
    try {
      localStorage.setItem(STORAGE_KEYS.theme, mode)
    } catch {
      // ignore storage errors
    }
    applyTheme(mode)
  }

  function refresh() {
    void queryClient.invalidateQueries({ queryKey: ['console', 'settings'] })
  }

  const data = settingsQuery.data

  return (
    <div className="space-y-6">
      <header className="flex flex-wrap items-start justify-between gap-4">
        <div className="space-y-1">
          <h1 className="hb-h1">Settings</h1>
          <p className="text-sm hb-muted">
            Appearance, worker health, and external retention and monitoring links
          </p>
        </div>

        <button
          type="button"
          className="hb-btn"
          onClick={refresh}
          disabled={settingsQuery.isFetching}
        >
          <RefreshCw
            size={15}
            aria-hidden
            className={settingsQuery.isFetching ? 'hb-spin' : undefined}
          />
          <span>{settingsQuery.isFetching ? 'Refreshing…' : 'Refresh'}</span>
        </button>
      </header>

      {/* Theme preference */}
      <section className="hb-surface p-5 space-y-3" aria-label="Appearance">
        <div>
          <h2 className="hb-h2">Appearance</h2>
          <p className="mt-1 text-sm hb-muted">
            Stored locally in this browser. Does not affect schedules or workers.
          </p>
        </div>
        <div className="hb-chip-group" role="group" aria-label="Theme">
          {(
            [
              ['light', 'Light', Sun],
              ['dark', 'Dark', Moon],
              ['system', 'System', Monitor],
            ] as const
          ).map(([mode, label, Icon]) => (
            <button
              key={mode}
              type="button"
              className="hb-chip"
              aria-pressed={themeMode === mode}
              onClick={() => chooseTheme(mode)}
            >
              <Icon size={15} aria-hidden />
              <span>{label}</span>
            </button>
          ))}
        </div>
      </section>

      {settingsQuery.isPending && (
        <div role="status" className="hb-surface p-6 flex items-center gap-3 text-sm hb-muted">
          <Loader2 size={17} className="hb-spin" aria-hidden />
          <span>Loading worker health and system settings…</span>
        </div>
      )}

      {settingsQuery.isError && (
        <div role="alert" className="hb-banner hb-banner-danger">
          <div>
            <strong className="block">Could not load system settings.</strong>
            <p className="hb-muted">
              {(settingsQuery.error as Error)?.message || 'Check server reachability and retry.'}
            </p>
          </div>
          <button type="button" className="hb-btn" onClick={refresh}>
            Retry
          </button>
        </div>
      )}

      {data && (
        <>
          {/* Workers */}
          <section className="space-y-3" aria-label="Worker health">
            <h2 className="hb-h2">Workers</h2>
            {data.workers.length === 0 ? (
              <div className="hb-surface p-5 text-sm hb-muted">No workers registered yet.</div>
            ) : (
              <div className="hb-surface hb-surface-table">
                <table className="hb-table" aria-label="Registered backup workers">
                  <thead>
                    <tr>
                      <th scope="col">Host</th>
                      <th scope="col">Status</th>
                      <th scope="col">Last heartbeat (Asia/Singapore)</th>
                      <th scope="col">Applied revision</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.workers.map((w) => (
                      <tr key={w.worker_id}>
                        <th scope="row" className="font-normal">
                          <div className="font-semibold">{w.display_name}</div>
                          <div className="hb-mono hb-muted text-xs">{w.worker_id}</div>
                        </th>
                        <td>
                          <span className="hb-cell-label">Status</span>
                          {workerBadge(w)}
                        </td>
                        <td className="hb-tabular">
                          <span className="hb-cell-label">Last heartbeat</span>
                          <span>{formatSgtFull(w.last_seen_at)}</span>
                        </td>
                        <td className="hb-mono">
                          <span className="hb-cell-label">Applied revision</span>
                          <span>rev {w.applied_revision}</span>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          {/* Retention, monitoring & notifications */}
          <section
            className="hb-surface p-5 grid gap-5 md:grid-cols-2"
            aria-label="Retention and alerts"
          >
            <div className="space-y-2">
              <h2 className="hb-h2">Retention &amp; pruning</h2>
              <p className="text-sm font-medium">{data.retention_note}</p>
              <p className="text-sm hb-muted leading-relaxed">
                Snapshot expiry and pruning run directly on the NAS with native restic policies
                declared in infrastructure-as-code. This console holds no repository keys and
                cannot delete backups.
              </p>
              <div className="flex flex-wrap gap-3 pt-1 text-sm">
                {data.retention_policy_url && (
                  <a
                    href={data.retention_policy_url}
                    target="_blank"
                    rel="noreferrer"
                    className="inline-flex items-center gap-1.5 text-[var(--hb-action)] hb-link"
                  >
                    Retention policy <ExternalLink size={14} aria-hidden />
                  </a>
                )}
                {data.monitoring_url && (
                  <a
                    href={data.monitoring_url}
                    target="_blank"
                    rel="noreferrer"
                    className="inline-flex items-center gap-1.5 text-[var(--hb-action)] hb-link"
                  >
                    NAS &amp; storage monitoring <ExternalLink size={14} aria-hidden />
                  </a>
                )}
              </div>
            </div>

            <div className="space-y-2">
              <h2 className="hb-h2">Failure notifications</h2>
              <div className="flex items-center gap-2">
                {data.email_notifications_configured ? (
                  <span className="hb-pill hb-pill-good">
                    <CheckCircle2 size={12} aria-hidden />
                    Failure email configured
                  </span>
                ) : (
                  <span className="hb-pill hb-pill-neutral">
                    <Mail size={12} aria-hidden />
                    Failure email not configured
                  </span>
                )}
              </div>
              <p className="text-sm hb-muted leading-relaxed">
                Sends at most one redacted notification per failed backup attempt. Independent
                worker-heartbeat and stale-backup alerts are evaluated by external Prometheus rules.
              </p>
              {data.archived_services_count > 0 && (
                <p className="text-xs hb-muted pt-1">
                  {data.archived_services_count} archived{' '}
                  {data.archived_services_count === 1 ? 'service' : 'services'} preserved in{' '}
                  <Link to="/activity" className="text-[var(--hb-action)] hb-link">
                    Activity history
                  </Link>
                  .
                </p>
              )}
            </div>
          </section>
        </>
      )}
    </div>
  )
}
