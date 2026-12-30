import { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  AlertTriangle,
  Archive,
  CheckCircle2,
  Loader2,
  RefreshCw,
  ShieldCheck,
} from 'lucide-react'
import {
  consoleApi,
  formatBytes,
  formatSgtClock,
  formatSgtFull,
  formatSgtShort,
  type ActivityItemView,
} from './api'

type StatusFilter = 'All' | 'failed' | 'verified' | 'running'

function statusBadge(item: ActivityItemView) {
  switch (item.status) {
    case 'verified':
      return (
        <span className="hb-pill hb-pill-good">
          <CheckCircle2 size={12} aria-hidden />
          {item.kind === 'probe' ? 'Connected' : 'Verified'}
        </span>
      )
    case 'queued':
    case 'running':
      return (
        <span className="hb-pill hb-pill-action">
          <Loader2 size={12} className="hb-spin" aria-hidden />
          {item.status === 'queued' ? 'Queued' : 'Running'}
        </span>
      )
    case 'expired':
      return <span className="hb-pill hb-pill-warn">Expired</span>
    default:
      return (
        <span className="hb-pill hb-pill-danger">
          <AlertTriangle size={12} aria-hidden />
          Failed
        </span>
      )
  }
}

export default function ActivityPage() {
  const queryClient = useQueryClient()
  const [statusFilter, setStatusFilter] = useState<StatusFilter>('All')
  const [workerFilter, setWorkerFilter] = useState<string>('all')
  const [includeArchived, setIncludeArchived] = useState(true)

  const activityQuery = useQuery({
    queryKey: ['console', 'activity', { includeArchived, statusFilter, workerFilter }],
    queryFn: () =>
      consoleApi.listActivity({
        include_archived: includeArchived,
        status:
          statusFilter === 'All' || statusFilter === 'running' ? undefined : statusFilter,
        worker_id: workerFilter === 'all' ? undefined : workerFilter,
      }),
    refetchInterval: 15_000,
  })

  const items = useMemo(() => activityQuery.data?.items ?? [], [activityQuery.data])

  const workers = useMemo(() => {
    const map = new Map<string, string>()
    for (const item of items) {
      map.set(item.worker_id, item.worker_name)
    }
    return Array.from(map.entries()).sort((a, b) => a[1].localeCompare(b[1]))
  }, [items])

  const filtered = useMemo(() => {
    return items.filter((item) => {
      if (workerFilter !== 'all' && item.worker_id !== workerFilter) return false
      if (statusFilter === 'failed' && item.status !== 'failed' && item.status !== 'expired') {
        return false
      }
      if (statusFilter === 'verified' && item.status !== 'verified') return false
      if (statusFilter === 'running' && item.status !== 'running' && item.status !== 'queued') {
        return false
      }
      return true
    })
  }, [items, statusFilter, workerFilter])

  const counts = useMemo(
    () => ({
      All: items.length,
      failed: items.filter((i) => i.status === 'failed' || i.status === 'expired').length,
      verified: items.filter((i) => i.status === 'verified').length,
      running: items.filter((i) => i.status === 'running' || i.status === 'queued').length,
    }),
    [items],
  )

  function refresh() {
    void queryClient.invalidateQueries({ queryKey: ['console', 'activity'] })
  }

  return (
    <div className="space-y-6">
      <header className="flex flex-wrap items-start justify-between gap-4">
        <div className="space-y-1">
          <h1 className="hb-h1">Activity</h1>
          <p className="text-sm hb-muted hb-tabular">
            Backups, connection checks, and preserved history · Times in Asia/Singapore
            {activityQuery.dataUpdatedAt > 0 && !activityQuery.isError
              ? ` · Updated ${formatSgtClock(activityQuery.dataUpdatedAt)}`
              : ''}
          </p>
        </div>

        <button
          type="button"
          className="hb-btn"
          onClick={refresh}
          disabled={activityQuery.isFetching}
        >
          <RefreshCw
            size={15}
            aria-hidden
            className={activityQuery.isFetching ? 'hb-spin' : undefined}
          />
          <span>{activityQuery.isFetching ? 'Refreshing…' : 'Refresh'}</span>
        </button>
      </header>

      {activityQuery.isPending && (
        <div role="status" className="hb-surface p-6 flex items-center gap-3 text-sm hb-muted">
          <Loader2 size={17} className="hb-spin" aria-hidden />
          <span>Loading activity history…</span>
        </div>
      )}

      {activityQuery.isError && (
        <div role="alert" className="hb-banner hb-banner-danger">
          <div className="space-y-1">
            <strong className="block">Could not load activity history.</strong>
            <p className="hb-muted">
              {(activityQuery.error as Error)?.message || 'Check server reachability and retry.'}
            </p>
          </div>
          <button type="button" className="hb-btn" onClick={refresh}>
            Retry
          </button>
        </div>
      )}

      {!activityQuery.isPending && !activityQuery.isError && (
        <section className="space-y-4">
          <div className="hb-toolbar">
            <div className="hb-chip-group" role="group" aria-label="Filter activity by status">
              {(
                [
                  ['All', 'All'],
                  ['failed', 'Failed'],
                  ['verified', 'Verified'],
                  ['running', 'In progress'],
                ] as [StatusFilter, string][]
              ).map(([key, label]) => (
                <button
                  key={key}
                  type="button"
                  className="hb-chip"
                  aria-pressed={statusFilter === key}
                  onClick={() => setStatusFilter(key)}
                >
                  <span>{label}</span>
                  <span className="hb-tabular opacity-75">{counts[key]}</span>
                </button>
              ))}
            </div>

            <div className="flex flex-wrap items-center gap-3">
              {workers.length > 0 && (
                <label className="flex items-center gap-2 text-sm">
                  <span className="hb-muted">Host</span>
                  <select
                    aria-label="Filter by host"
                    className="hb-input w-auto"
                    value={workerFilter}
                    onChange={(e) => setWorkerFilter(e.target.value)}
                  >
                    <option value="all">All hosts</option>
                    {workers.map(([id, name]) => (
                      <option key={id} value={id}>
                        {name}
                      </option>
                    ))}
                  </select>
                </label>
              )}

              <label className="flex items-center gap-2 text-sm">
                <input
                  type="checkbox"
                  className="size-4 accent-[var(--hb-action)]"
                  checked={includeArchived}
                  onChange={(e) => setIncludeArchived(e.target.checked)}
                />
                <span>Include archived services</span>
              </label>
            </div>
          </div>

          {filtered.length === 0 ? (
            <div role="status" className="hb-surface p-6 text-center space-y-2">
              <p className="font-medium">No activity matches the current filter.</p>
              <button
                type="button"
                className="hb-btn"
                onClick={() => {
                  setStatusFilter('All')
                  setWorkerFilter('all')
                  setIncludeArchived(true)
                }}
              >
                Clear filters
              </button>
            </div>
          ) : (
            <div className="hb-surface hb-surface-table">
              <table className="hb-table" aria-label="Backup and probe activity">
                <thead>
                  <tr>
                    <th scope="col" className="w-[24%]">
                      Service &amp; host
                    </th>
                    <th scope="col" className="w-[18%]">
                      Time (Asia/Singapore)
                    </th>
                    <th scope="col" className="w-[14%]">
                      Type
                    </th>
                    <th scope="col" className="w-[16%]">
                      Result
                    </th>
                    <th scope="col" className="w-[28%]">
                      Details
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {filtered.map((item) => (
                    <tr key={item.attempt_id}>
                      <th scope="row" className="font-normal">
                        <div className="space-y-1">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <Link
                              to={`/services/${item.service_id}`}
                              className="hb-link font-semibold text-[var(--hb-ink)] no-underline"
                            >
                              {item.service_name}
                            </Link>
                            {item.service_archived && (
                              <span className="hb-pill hb-pill-neutral">
                                <Archive size={11} aria-hidden />
                                Archived
                              </span>
                            )}
                          </div>
                          <div className="text-xs hb-muted">{item.worker_name}</div>
                        </div>
                      </th>
                      <td className="hb-tabular">
                        <span className="hb-cell-label">Time</span>
                        <div className="font-medium">
                          {formatSgtFull(item.cut_time || item.started_at || item.requested_at)}
                        </div>
                        {item.finished_at && (
                          <div className="text-xs hb-muted">
                            Finished {formatSgtShort(item.finished_at)}
                          </div>
                        )}
                      </td>
                      <td>
                        <span className="hb-cell-label">Type</span>
                        <span>
                          {item.kind === 'probe'
                            ? 'Connection test'
                            : item.trigger === 'manual'
                              ? 'Manual backup'
                              : 'Scheduled backup'}
                        </span>
                      </td>
                      <td>
                        <span className="hb-cell-label">Result</span>
                        <div className="flex flex-wrap gap-1.5">
                          {statusBadge(item)}
                          {item.restore_tested_at && (
                            <span className="hb-pill hb-pill-action">
                              <ShieldCheck size={12} aria-hidden />
                              Restore tested
                            </span>
                          )}
                        </div>
                      </td>
                      <td>
                        <span className="hb-cell-label">Details</span>
                        <p className="text-sm hb-muted">{item.message || '—'}</p>
                        {item.bytes_total != null && (
                          <p className="text-xs hb-muted hb-tabular">
                            {formatBytes(item.bytes_total)}
                          </p>
                        )}
                        {item.snapshot_id && (
                          <details className="mt-1 text-xs hb-muted">
                            <summary className="cursor-pointer py-0.5 font-medium">
                              Snapshot ID
                            </summary>
                            <p className="hb-mono break-all text-[var(--hb-ink)]">
                              {item.snapshot_id}
                            </p>
                          </details>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      )}
    </div>
  )
}
