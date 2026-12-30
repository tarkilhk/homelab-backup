import { useEffect, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  AlertTriangle,
  Archive,
  ArrowLeft,
  BriefcaseBusiness,
  CalendarClock,
  CheckCircle2,
  CircleDashed,
  ExternalLink,
  Loader2,
  Play,
  PlugZap,
  RefreshCw,
  ShieldCheck,
  WifiOff,
  X,
} from 'lucide-react'
import { toast } from 'sonner'
import {
  consoleApi,
  formatBytes,
  formatRelativeAge,
  formatSgtFull,
  formatSgtShort,
  type AttemptView,
  type ServiceSummaryView,
} from './api'

const SCHEDULE_PRESETS = [
  { label: 'Daily 02:00', cron: '0 2 * * *' },
  { label: 'Every 6 hours', cron: '0 */6 * * *' },
  { label: 'Daily 04:30', cron: '30 4 * * *' },
]

function attemptBadge(attempt: AttemptView) {
  switch (attempt.status) {
    case 'verified':
      return (
        <span className="hb-pill hb-pill-good">
          <CheckCircle2 size={12} aria-hidden />
          {attempt.kind === 'probe' ? 'Connected' : 'Verified'}
        </span>
      )
    case 'queued':
      return (
        <span className="hb-pill hb-pill-action">
          <Loader2 size={12} className="hb-spin" aria-hidden />
          Queued
        </span>
      )
    case 'running':
      return (
        <span className="hb-pill hb-pill-action">
          <Loader2 size={12} className="hb-spin" aria-hidden />
          Running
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

function ScheduleEditor({
  service,
  onClose,
}: {
  service: ServiceSummaryView
  onClose: () => void
}) {
  const queryClient = useQueryClient()
  const [cron, setCron] = useState(service.schedule_cron ?? '0 2 * * *')
  const [enabled, setEnabled] = useState(service.enabled)
  const [labels, setLabels] = useState<string[]>(service.labels)
  const [newLabel, setNewLabel] = useState('')
  const [confirmArchive, setConfirmArchive] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const archiveMutation = useMutation({
    mutationFn: () => consoleApi.archiveService(service.service_id),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['console', 'service', service.service_id] })
      void queryClient.invalidateQueries({ queryKey: ['console', 'services'] })
      void queryClient.invalidateQueries({ queryKey: ['console', 'activity'] })
      toast.success(`Archived ${service.name}. Recovery history remains preserved.`)
      onClose()
    },
    onError: (err: Error) => {
      setError(err.message)
    },
  })

  const saveMutation = useMutation({
    mutationFn: () =>
      consoleApi.updateService(service.service_id, {
        schedule_cron: cron,
        enabled,
        labels,
      }),
    onSuccess: (updated) => {
      void queryClient.invalidateQueries({ queryKey: ['console', 'service', service.service_id] })
      void queryClient.invalidateQueries({ queryKey: ['console', 'services'] })
      toast.success(
        updated.sync_pending
          ? 'Schedule saved. Waiting for worker acknowledgement.'
          : 'Service updated.',
      )
      onClose()
    },
    onError: (err: Error) => {
      setError(err.message)
    },
  })

  function addLabel() {
    const cleaned = newLabel.trim().replace(/\s+/g, ' ')
    if (!cleaned) return
    if (labels.some((l) => l.toLowerCase() === cleaned.toLowerCase())) {
      setNewLabel('')
      return
    }
    setLabels((curr) => [...curr, cleaned])
    setNewLabel('')
  }

  return (
    <form
      aria-label="Edit schedule and labels"
      className="hb-surface p-5 space-y-5"
      onSubmit={(e) => {
        e.preventDefault()
        setError(null)
        saveMutation.mutate()
      }}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="hb-h2">Edit schedule &amp; labels</h2>
        <button type="button" className="hb-btn hb-btn-ghost" onClick={onClose}>
          Close
        </button>
      </div>

      <div className="grid gap-5 md:grid-cols-2">
        <div className="space-y-3">
          <div className="space-y-1.5">
            <label htmlFor="schedule-cron" className="block text-sm font-medium">
              Cron schedule (Asia/Singapore)
            </label>
            <input
              id="schedule-cron"
              type="text"
              className="hb-input hb-mono"
              value={cron}
              onChange={(e) => setCron(e.target.value)}
              required
            />
            <div className="flex flex-wrap gap-1.5 pt-1">
              {SCHEDULE_PRESETS.map((preset) => (
                <button
                  key={preset.cron}
                  type="button"
                  className="hb-chip"
                  aria-pressed={cron.trim() === preset.cron}
                  onClick={() => setCron(preset.cron)}
                >
                  {preset.label}
                </button>
              ))}
            </div>
          </div>

          <label className="flex items-center gap-2.5 text-sm font-medium pt-1">
            <input
              type="checkbox"
              className="size-4 accent-[var(--hb-action)]"
              checked={enabled}
              onChange={(e) => setEnabled(e.target.checked)}
            />
            <span>Automatic scheduled backups enabled</span>
          </label>
          {!enabled && service.worker_status !== 'online' && (
            <p className="text-xs text-[var(--hb-warn)]">
              This worker is currently offline. Pausing takes effect only after the worker
              reconnects and acknowledges the change.
            </p>
          )}
        </div>

        <div className="space-y-2.5">
          <label htmlFor="add-label-input" className="block text-sm font-medium">
            Filter labels
          </label>
          <div className="flex gap-2">
            <input
              id="add-label-input"
              type="text"
              className="hb-input"
              placeholder="Add a label (e.g. Finance)"
              value={newLabel}
              onChange={(e) => setNewLabel(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') {
                  e.preventDefault()
                  addLabel()
                }
              }}
            />
            <button type="button" className="hb-btn" onClick={addLabel}>
              Add
            </button>
          </div>
          {labels.length > 0 && (
            <div className="flex flex-wrap gap-1.5 pt-1">
              {labels.map((label) => (
                <span key={label} className="hb-label-tag">
                  <span>{label}</span>
                  <button
                    type="button"
                    aria-label={`Remove label ${label}`}
                    className="p-0.5 hover:text-[var(--hb-ink)]"
                    onClick={() => setLabels((curr) => curr.filter((x) => x !== label))}
                  >
                    <X size={12} aria-hidden />
                  </button>
                </span>
              ))}
            </div>
          )}
          <p className="text-xs hb-muted">
            Labels filter the Services list only. They do not change the backup schedule or stable
            snapshot tag.
          </p>
        </div>
      </div>

      {error && (
        <p role="alert" className="text-sm text-[var(--hb-danger)]">
          {error}
        </p>
      )}

      <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
        <div className="flex flex-wrap items-center gap-2">
          <button type="submit" className="hb-btn hb-btn-primary" disabled={saveMutation.isPending}>
            {saveMutation.isPending ? (
              <>
                <Loader2 size={15} className="hb-spin" aria-hidden />
                Saving…
              </>
            ) : (
              'Save changes'
            )}
          </button>
          <button type="button" className="hb-btn" onClick={onClose}>
            Cancel
          </button>
        </div>

        {!confirmArchive ? (
          <button
            type="button"
            className="hb-btn hb-btn-ghost"
            onClick={() => setConfirmArchive(true)}
          >
            <Archive size={15} aria-hidden />
            <span>Archive service</span>
          </button>
        ) : (
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-xs text-[var(--hb-danger)]">
              Stop future runs and keep history read-only?
            </span>
            <button
              type="button"
              className="hb-btn text-[var(--hb-danger)]"
              disabled={archiveMutation.isPending}
              onClick={() => archiveMutation.mutate()}
            >
              {archiveMutation.isPending ? 'Archiving…' : 'Confirm archive'}
            </button>
            <button
              type="button"
              className="hb-btn hb-btn-ghost"
              onClick={() => setConfirmArchive(false)}
            >
              Keep active
            </button>
          </div>
        )}
      </div>
    </form>
  )
}

export default function ServiceDetailPage() {
  const { serviceId = '' } = useParams()
  const queryClient = useQueryClient()
  const [nowMs, setNowMs] = useState(Date.now)
  const [editing, setEditing] = useState(false)
  const [activeTab, setActiveTab] = useState<'points' | 'activity'>('points')
  const [trackedAttemptId, setTrackedAttemptId] = useState<string | null>(null)

  useEffect(() => {
    const timer = window.setInterval(() => setNowMs(Date.now()), 30_000)
    return () => window.clearInterval(timer)
  }, [])

  const sessionQuery = useQuery({
    queryKey: ['console', 'session'],
    queryFn: consoleApi.getSession,
  })
  const isOperator = sessionQuery.data?.role === 'operator'

  const detailQuery = useQuery({
    queryKey: ['console', 'service', serviceId],
    queryFn: () => consoleApi.getServiceDetail(serviceId),
    enabled: Boolean(serviceId),
    refetchInterval: (query) => {
      const data = query.state.data
      if (!data) return 5_000
      const hasInFlight =
        data.service.sync_pending ||
        data.attempts.some((a) => a.status === 'queued' || a.status === 'running')
      return hasInFlight ? 1_200 : 15_000
    },
  })

  const backupMutation = useMutation({
    mutationFn: () => consoleApi.requestBackup(serviceId),
    onSuccess: (attempt) => {
      setTrackedAttemptId(attempt.attempt_id)
      void queryClient.invalidateQueries({ queryKey: ['console', 'service', serviceId] })
      void queryClient.invalidateQueries({ queryKey: ['console', 'services'] })
    },
    onError: (err: Error) => {
      toast.error(err.message)
    },
  })

  const probeMutation = useMutation({
    mutationFn: () => consoleApi.requestProbe(serviceId),
    onSuccess: (attempt) => {
      setTrackedAttemptId(attempt.attempt_id)
      void queryClient.invalidateQueries({ queryKey: ['console', 'service', serviceId] })
    },
    onError: (err: Error) => {
      toast.error(err.message)
    },
  })

  function refresh() {
    setNowMs(Date.now())
    void queryClient.invalidateQueries({ queryKey: ['console', 'service', serviceId] })
  }

  if (detailQuery.isPending) {
    return (
      <div role="status" className="hb-surface p-6 flex items-center gap-3 text-sm hb-muted">
        <Loader2 size={17} className="hb-spin" aria-hidden />
        <span>Loading service details…</span>
      </div>
    )
  }

  if (detailQuery.isError || !detailQuery.data) {
    return (
      <div className="space-y-4">
        <Link to="/" className="hb-btn">
          <ArrowLeft size={15} aria-hidden />
          Back to Services
        </Link>
        <div role="alert" className="hb-banner hb-banner-danger">
          <div>
            <strong className="block">Could not load this service.</strong>
            <p className="hb-muted">
              {(detailQuery.error as Error)?.message || 'The service may not exist.'}
            </p>
          </div>
          <button type="button" className="hb-btn" onClick={refresh}>
            Retry
          </button>
        </div>
      </div>
    )
  }

  const { service, recovery_points: recoveryPoints, attempts } = detailQuery.data
  const verified = service.last_verified_attempt
  const tested = service.last_restore_tested_attempt

  const activeAttempt =
    attempts.find((a) => a.status === 'queued' || a.status === 'running') ??
    (trackedAttemptId ? attempts.find((a) => a.attempt_id === trackedAttemptId) ?? null : null)

  const backupInFlight = attempts.some(
    (a) => a.kind === 'backup' && (a.status === 'queued' || a.status === 'running'),
  )
  const probeInFlight = attempts.some(
    (a) => a.kind === 'probe' && (a.status === 'queued' || a.status === 'running'),
  )
  const archived = Boolean(service.archived_at)
  const workerReady = !archived && service.worker_status === 'online' && !service.profile_missing

  return (
    <div className="space-y-6">
      <nav aria-label="Breadcrumb">
        <Link
          to="/"
          className="inline-flex items-center gap-1.5 text-sm hb-muted hb-link no-underline"
        >
          <ArrowLeft size={14} aria-hidden />
          <span>Services</span>
        </Link>
      </nav>

      <header className="flex flex-wrap items-start justify-between gap-4">
        <div className="space-y-2">
          <div className="flex flex-wrap items-center gap-2.5">
            <h1 className="hb-h1">{service.name}</h1>
            {service.tier === 'work' && (
              <span className="hb-pill hb-pill-action">
                <BriefcaseBusiness size={12} aria-hidden />
                Work
              </span>
            )}
            <span
              className={
                service.worker_status === 'online'
                  ? 'hb-pill hb-pill-good'
                  : service.worker_status === 'catalog_mismatch'
                    ? 'hb-pill hb-pill-danger'
                    : 'hb-pill hb-pill-warn'
              }
            >
              {service.worker_status === 'online' ? (
                <span className="hb-dot" aria-hidden />
              ) : (
                <WifiOff size={12} aria-hidden />
              )}
              {service.worker_name} ·{' '}
              {service.worker_status === 'online'
                ? 'Online'
                : service.worker_status === 'catalog_mismatch'
                  ? 'Catalog mismatch'
                  : service.worker_status === 'never_reported'
                    ? 'Never reported'
                    : 'Offline'}
            </span>
            {archived && (
              <span className="hb-pill hb-pill-neutral">
                <Archive size={12} aria-hidden />
                Archived
              </span>
            )}
            {service.sync_pending && (
              <span className="hb-pill hb-pill-warn">Pending worker sync</span>
            )}
          </div>

          <p className="text-sm hb-muted max-w-[68ch]">{service.status_detail}</p>

          {service.labels.length > 0 && (
            <div className="flex flex-wrap gap-1.5">
              {service.labels.map((label) => (
                <span key={label} className="hb-label-tag">
                  {label}
                </span>
              ))}
            </div>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {isOperator && !archived ? (
            <>
              <button
                type="button"
                className="hb-btn hb-btn-primary"
                disabled={!workerReady || backupInFlight || backupMutation.isPending}
                onClick={() => backupMutation.mutate()}
              >
                {backupMutation.isPending || backupInFlight ? (
                  <>
                    <Loader2 size={15} className="hb-spin" aria-hidden />
                    <span>{backupMutation.isPending ? 'Requesting…' : 'Backup in progress…'}</span>
                  </>
                ) : (
                  <>
                    <Play size={15} aria-hidden />
                    <span>Back up now</span>
                  </>
                )}
              </button>

              <button
                type="button"
                className="hb-btn"
                disabled={!workerReady || probeInFlight || probeMutation.isPending}
                onClick={() => probeMutation.mutate()}
              >
                {probeMutation.isPending || probeInFlight ? (
                  <>
                    <Loader2 size={15} className="hb-spin" aria-hidden />
                    <span>Testing…</span>
                  </>
                ) : (
                  <>
                    <PlugZap size={15} aria-hidden />
                    <span>Test connection</span>
                  </>
                )}
              </button>

              <button
                type="button"
                className="hb-btn"
                disabled={service.worker_status === 'catalog_mismatch'}
                aria-expanded={editing}
                onClick={() => setEditing((v) => !v)}
              >
                <CalendarClock size={15} aria-hidden />
                <span>Edit schedule</span>
              </button>
            </>
          ) : (
            <span className="hb-pill hb-pill-neutral">
              {archived ? 'Archived · Read-only' : 'Read-only viewer'}
            </span>
          )}

          <button
            type="button"
            className="hb-btn"
            aria-label="Refresh service"
            onClick={refresh}
            disabled={detailQuery.isFetching}
          >
            <RefreshCw
              size={15}
              aria-hidden
              className={detailQuery.isFetching ? 'hb-spin' : undefined}
            />
          </button>
        </div>
      </header>

      {activeAttempt && (
        <div
          role="status"
          aria-live="polite"
          className={
            activeAttempt.status === 'failed' || activeAttempt.status === 'expired'
              ? 'hb-banner hb-banner-danger'
              : activeAttempt.status === 'verified'
                ? 'hb-banner hb-banner-action'
                : 'hb-banner hb-banner-action'
          }
        >
          <div className="space-y-1">
            <div className="flex flex-wrap items-center gap-2">
              <strong>
                {activeAttempt.kind === 'probe' ? 'Connection test' : 'Backup attempt'}
              </strong>
              {attemptBadge(activeAttempt)}
            </div>
            <p className="hb-muted text-sm">
              {activeAttempt.message ||
                (activeAttempt.status === 'queued'
                  ? `Queued for ${service.worker_name}.`
                  : activeAttempt.status === 'running'
                    ? `Running on ${service.worker_name}.`
                    : 'Completed.')}
            </p>
          </div>
          {activeAttempt.status !== 'queued' && activeAttempt.status !== 'running' && (
            <button
              type="button"
              className="hb-btn hb-btn-ghost"
              onClick={() => setTrackedAttemptId(null)}
            >
              Dismiss
            </button>
          )}
        </div>
      )}

      {editing && isOperator && (
        <ScheduleEditor service={service} onClose={() => setEditing(false)} />
      )}

      {/* Signature protection timeline strip */}
      <section aria-label="Recovery summary" className="hb-strip">
        <div className="hb-strip-cell space-y-1.5">
          <div className="text-xs font-semibold uppercase tracking-[0.06em] hb-muted">
            Last verified copy
          </div>
          {verified ? (
            <div className="space-y-1 hb-tabular">
              <div className="flex items-center gap-2 text-lg font-semibold">
                <CheckCircle2 size={18} aria-hidden className="text-[var(--hb-good)] shrink-0" />
                <span>{formatSgtShort(verified.cut_time || verified.finished_at)}</span>
              </div>
              <p className="text-xs hb-muted">
                {formatRelativeAge(verified.cut_time || verified.finished_at, nowMs)} ·{' '}
                {formatBytes(verified.bytes_total)} · Verified by worker readback
              </p>
            </div>
          ) : (
            <div className="space-y-1">
              <div className="flex items-center gap-2 text-base font-semibold hb-muted">
                <CircleDashed size={17} aria-hidden />
                <span>No verified backup yet</span>
              </div>
              <p className="text-xs hb-muted">
                Start a manual backup or wait for the next scheduled run.
              </p>
            </div>
          )}
        </div>

        <div className="hb-strip-cell space-y-1.5">
          <div className="text-xs font-semibold uppercase tracking-[0.06em] hb-muted">
            Last restore tested
          </div>
          {tested ? (
            <div className="space-y-1 hb-tabular">
              <div className="flex items-center gap-2 text-lg font-semibold">
                <ShieldCheck size={18} aria-hidden className="text-[var(--hb-good)] shrink-0" />
                <span>{formatSgtShort(tested.restore_tested_at)}</span>
              </div>
              <p className="text-xs hb-muted">
                {service.latest_verified_is_restore_tested
                  ? 'Isolated drill verified the latest copy.'
                  : `Isolated drill verified an earlier copy from ${formatSgtShort(tested.cut_time || tested.finished_at)}.`}
              </p>
            </div>
          ) : (
            <div className="space-y-1">
              <div className="flex items-center gap-2 text-base font-semibold hb-muted">
                <CircleDashed size={17} aria-hidden />
                <span>No restore test recorded</span>
              </div>
              <p className="text-xs hb-muted">
                Import a signed drill receipt via the local CLI after testing in isolation.
              </p>
            </div>
          )}
        </div>

        <div className="hb-strip-cell space-y-1.5">
          <div className="text-xs font-semibold uppercase tracking-[0.06em] hb-muted">
            Next 3 runs (Asia/Singapore)
          </div>
          {service.enabled && service.next_runs.length > 0 ? (
            <div className="space-y-1">
              <ul className="space-y-0.5 text-sm hb-tabular font-medium">
                {service.next_runs.map((ts) => (
                  <li key={ts}>{formatSgtShort(ts)}</li>
                ))}
              </ul>
              {service.schedule_cron && (
                <p className="text-xs hb-muted">
                  Cron <span className="hb-mono">{service.schedule_cron}</span>
                </p>
              )}
            </div>
          ) : (
            <div className="space-y-1">
              <p className="text-base font-semibold hb-muted">
                {service.enabled
                  ? 'Not scheduled'
                  : service.sync_pending
                    ? 'Pause pending — backups may continue'
                    : 'Schedule paused'}
              </p>
              {service.schedule_cron && (
                <p className="text-xs hb-muted">
                  Saved cron <span className="hb-mono">{service.schedule_cron}</span>
                </p>
              )}
            </div>
          )}
        </div>
      </section>

      {/* Scope, exclusions, recovery instructions & externally managed retention */}
      <section aria-label="Protection scope and retention" className="hb-surface p-5">
        <div className="grid gap-5 md:grid-cols-2">
          <div className="space-y-3">
            <div>
              <h2 className="hb-h2">What is protected</h2>
              <p className="mt-1 text-sm leading-relaxed max-w-[65ch]">{service.scope_summary}</p>
            </div>
            {service.exclusions_summary && (
              <div>
                <h3 className="text-xs font-semibold uppercase tracking-[0.06em] hb-muted">
                  Excluded
                </h3>
                <p className="mt-1 text-sm hb-muted max-w-[65ch]">{service.exclusions_summary}</p>
              </div>
            )}
          </div>

          <div className="space-y-3">
            {service.recovery_note && (
              <div>
                <h2 className="hb-h2">Recovery prerequisites</h2>
                <p className="mt-1 text-sm hb-muted leading-relaxed max-w-[65ch]">
                  {service.recovery_note}
                </p>
              </div>
            )}
            <div className="pt-1">
              <h3 className="text-xs font-semibold uppercase tracking-[0.06em] hb-muted">
                Retention
              </h3>
              <p className="mt-1 text-sm font-medium">{service.retention_note}</p>
              <div className="mt-1.5 flex flex-wrap gap-3 text-xs">
                {service.retention_policy_url && (
                  <a
                    href={service.retention_policy_url}
                    target="_blank"
                    rel="noreferrer"
                    className="inline-flex items-center gap-1 text-[var(--hb-action)] hb-link"
                  >
                    View policy <ExternalLink size={12} aria-hidden />
                  </a>
                )}
                {service.monitoring_url && (
                  <a
                    href={service.monitoring_url}
                    target="_blank"
                    rel="noreferrer"
                    className="inline-flex items-center gap-1 text-[var(--hb-action)] hb-link"
                  >
                    Storage monitoring <ExternalLink size={12} aria-hidden />
                  </a>
                )}
              </div>
            </div>
          </div>
        </div>
      </section>

      {/* Recovery points & Activity */}
      <section className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="hb-chip-group" role="tablist" aria-label="Service history">
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === 'points'}
              aria-pressed={activeTab === 'points'}
              className="hb-chip"
              onClick={() => setActiveTab('points')}
            >
              Recovery points <span className="hb-tabular opacity-75">{recoveryPoints.length}</span>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === 'activity'}
              aria-pressed={activeTab === 'activity'}
              className="hb-chip"
              onClick={() => setActiveTab('activity')}
            >
              All activity <span className="hb-tabular opacity-75">{attempts.length}</span>
            </button>
          </div>
        </div>

        {activeTab === 'points' ? (
          recoveryPoints.length === 0 ? (
            <div className="hb-surface p-6 text-sm hb-muted">
              No verified recovery points recorded yet for this service.
            </div>
          ) : (
            <div className="hb-surface divide-y divide-[var(--hb-border)]">
              {recoveryPoints.map((point) => (
                <article key={point.attempt_id} className="p-4 space-y-2">
                  <div className="flex flex-wrap items-center justify-between gap-3">
                    <div className="space-y-0.5 hb-tabular">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-semibold">
                          {formatSgtFull(point.cut_time || point.finished_at)}
                        </span>
                        <span className="hb-pill hb-pill-good">
                          <CheckCircle2 size={12} aria-hidden />
                          Readback verified
                        </span>
                        {point.restore_tested_at && (
                          <span className="hb-pill hb-pill-action">
                            <ShieldCheck size={12} aria-hidden />
                            Restore tested · {formatSgtShort(point.restore_tested_at)}
                          </span>
                        )}
                      </div>
                      <p className="text-xs hb-muted">
                        {point.trigger === 'manual' ? 'Manual backup' : 'Scheduled backup'} ·{' '}
                        {formatBytes(point.bytes_total)}
                      </p>
                    </div>
                  </div>

                  <details className="text-xs hb-muted">
                    <summary className="cursor-pointer py-1 font-medium">
                      Snapshot &amp; verification details
                    </summary>
                    <dl className="mt-2 grid gap-1.5 sm:grid-cols-2 hb-mono text-xs">
                      <div>
                        <dt className="hb-muted font-sans">Service UUID</dt>
                        <dd className="break-all text-[var(--hb-ink)]">{service.service_id}</dd>
                      </div>
                      <div>
                        <dt className="hb-muted font-sans">Snapshot ID</dt>
                        <dd className="break-all text-[var(--hb-ink)]">
                          {point.snapshot_id ?? '—'}
                        </dd>
                      </div>
                      <div>
                        <dt className="hb-muted font-sans">Manifest digest</dt>
                        <dd className="break-all text-[var(--hb-ink)]">
                          {point.manifest_digest ?? '—'}
                        </dd>
                      </div>
                      <div>
                        <dt className="hb-muted font-sans">Repository ID</dt>
                        <dd className="break-all text-[var(--hb-ink)]">
                          {point.repository_id ?? '—'}
                        </dd>
                      </div>
                      {point.source_version && (
                        <div>
                          <dt className="hb-muted font-sans">Source version</dt>
                          <dd className="text-[var(--hb-ink)]">{point.source_version}</dd>
                        </div>
                      )}
                      {point.restore_drill_id && (
                        <div>
                          <dt className="hb-muted font-sans">Drill receipt ID</dt>
                          <dd className="break-all text-[var(--hb-ink)]">
                            {point.restore_drill_id}
                          </dd>
                        </div>
                      )}
                    </dl>
                  </details>
                </article>
              ))}
            </div>
          )
        ) : attempts.length === 0 ? (
          <div className="hb-surface p-6 text-sm hb-muted">No attempts recorded yet.</div>
        ) : (
          <div className="hb-surface hb-surface-table">
            <table className="hb-table" aria-label="Service attempt history">
              <thead>
                <tr>
                  <th scope="col">Time (Asia/Singapore)</th>
                  <th scope="col">Type</th>
                  <th scope="col">Status</th>
                  <th scope="col">Details</th>
                </tr>
              </thead>
              <tbody>
                {attempts.map((a) => (
                  <tr key={a.attempt_id}>
                    <th scope="row" className="font-normal hb-tabular">
                      <span className="hb-cell-label">Time</span>
                      <div className="font-medium">{formatSgtFull(a.started_at || a.requested_at)}</div>
                      {a.finished_at && (
                        <div className="text-xs hb-muted">
                          Finished {formatSgtShort(a.finished_at)}
                        </div>
                      )}
                    </th>
                    <td>
                      <span className="hb-cell-label">Type</span>
                      <span>
                        {a.kind === 'probe'
                          ? 'Connection test'
                          : a.trigger === 'manual'
                            ? 'Manual backup'
                            : 'Scheduled backup'}
                      </span>
                    </td>
                    <td>
                      <span className="hb-cell-label">Status</span>
                      {attemptBadge(a)}
                    </td>
                    <td>
                      <span className="hb-cell-label">Details</span>
                      <p className="text-sm hb-muted">{a.message || '—'}</p>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  )
}
