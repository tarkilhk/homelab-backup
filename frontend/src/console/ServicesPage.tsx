import { useEffect, useMemo, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  AlertTriangle,
  BriefcaseBusiness,
  CheckCircle2,
  CircleDashed,
  Clock,
  Loader2,
  Play,
  Plus,
  RefreshCw,
  Search,
  ShieldCheck,
  WifiOff,
} from 'lucide-react'
import { toast } from 'sonner'
import {
  consoleApi,
  formatRelativeAge,
  formatSgtClock,
  formatSgtShort,
  type ServiceSummaryView,
  type UnscheduledProfileView,
} from './api'

type StatusFilter = 'All' | 'Work' | 'Needs attention'

const ATTENTION_STATUSES = new Set([
  'overdue',
  'failed',
  'worker_offline',
  'worker_never_reported',
  'catalog_mismatch',
  'profile_missing',
  'no_verified_backup',
  'unscheduled',
])

function statusPillClass(code: ServiceSummaryView['status_code']): string {
  switch (code) {
    case 'healthy':
      return 'hb-pill hb-pill-good'
    case 'running':
      return 'hb-pill hb-pill-action'
    case 'failed':
    case 'catalog_mismatch':
    case 'profile_missing':
      return 'hb-pill hb-pill-danger'
    case 'disabled':
      return 'hb-pill hb-pill-neutral'
    default:
      return 'hb-pill hb-pill-warn'
  }
}

function hostBadge(service: ServiceSummaryView) {
  if (service.worker_status === 'online') {
    return (
      <span className="hb-pill hb-pill-neutral">
        <span className="hb-dot text-[var(--hb-good)]" aria-hidden />
        {service.worker_name}
      </span>
    )
  }
  if (service.worker_status === 'catalog_mismatch') {
    return (
      <span className="hb-pill hb-pill-danger">
        <AlertTriangle size={12} aria-hidden />
        {service.worker_name} · Catalog mismatch
      </span>
    )
  }
  return (
    <span className="hb-pill hb-pill-warn">
      <WifiOff size={12} aria-hidden />
      {service.worker_name} · {service.worker_status === 'never_reported' ? 'Never reported' : 'Offline'}
    </span>
  )
}

function SetupProfilePanel({
  profile,
  onClose,
}: {
  profile: UnscheduledProfileView
  onClose: () => void
}) {
  const queryClient = useQueryClient()
  const navigate = useNavigate()
  const [cron, setCron] = useState('0 2 * * *')
  const [labelsInput, setLabelsInput] = useState('')
  const [error, setError] = useState<string | null>(null)

  const createMutation = useMutation({
    mutationFn: () => {
      const labels = labelsInput
        .split(',')
        .map((s) => s.trim())
        .filter(Boolean)
      return consoleApi.createService({
        worker_id: profile.worker_id,
        profile_id: profile.profile_id,
        schedule_cron: cron,
        enabled: true,
        labels,
      })
    },
    onSuccess: (created) => {
      void queryClient.invalidateQueries({ queryKey: ['console', 'services'] })
      toast.success(`Scheduled ${created.name}. Waiting for worker sync.`)
      onClose()
      navigate(`/services/${created.service_id}`)
    },
    onError: (err: Error) => {
      setError(err.message)
    },
  })

  return (
    <form
      className="hb-surface p-4 space-y-3"
      onSubmit={(e) => {
        e.preventDefault()
        setError(null)
        createMutation.mutate()
      }}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="hb-h2">Set up {profile.display_name}</h3>
          <p className="text-sm hb-muted">
            Host: {profile.worker_name} · {profile.scope_summary}
          </p>
        </div>
        <button type="button" className="hb-btn hb-btn-ghost" onClick={onClose}>
          Cancel
        </button>
      </div>

      <div className="grid gap-3 sm:grid-cols-2">
        <label className="block space-y-1 text-sm">
          <span className="font-medium">Backup schedule (Asia/Singapore cron)</span>
          <input
            type="text"
            className="hb-input hb-mono"
            value={cron}
            onChange={(e) => setCron(e.target.value)}
            required
          />
        </label>
        <label className="block space-y-1 text-sm">
          <span className="font-medium">Optional filter labels (comma-separated)</span>
          <input
            type="text"
            className="hb-input"
            placeholder="Finance, Work"
            value={labelsInput}
            onChange={(e) => setLabelsInput(e.target.value)}
          />
        </label>
      </div>

      {error && (
        <p role="alert" className="text-sm text-[var(--hb-danger)]">
          {error}
        </p>
      )}

      <div className="flex items-center gap-2">
        <button type="submit" className="hb-btn hb-btn-primary" disabled={createMutation.isPending}>
          {createMutation.isPending ? (
            <>
              <Loader2 size={15} className="hb-spin" aria-hidden />
              Saving schedule…
            </>
          ) : (
            'Save schedule'
          )}
        </button>
      </div>
    </form>
  )
}

export default function ServicesPage() {
  const queryClient = useQueryClient()
  const navigate = useNavigate()
  const [nowMs, setNowMs] = useState(Date.now)
  const [statusFilter, setStatusFilter] = useState<StatusFilter>('All')
  const [selectedLabel, setSelectedLabel] = useState<string | null>(null)
  const [search, setSearch] = useState('')
  const [setupProfile, setSetupProfile] = useState<UnscheduledProfileView | null>(null)
  const [triggeringId, setTriggeringId] = useState<string | null>(null)

  useEffect(() => {
    const timer = window.setInterval(() => setNowMs(Date.now()), 30_000)
    return () => window.clearInterval(timer)
  }, [])

  const sessionQuery = useQuery({
    queryKey: ['console', 'session'],
    queryFn: consoleApi.getSession,
  })
  const isOperator = sessionQuery.data?.role === 'operator'

  const overviewQuery = useQuery({
    queryKey: ['console', 'services'],
    queryFn: consoleApi.listServices,
    refetchInterval: (query) => {
      const data = query.state.data
      if (!data) return 15_000
      const hasActive = data.services.some(
        (s) => s.status_code === 'running' || s.sync_pending,
      )
      return hasActive ? 2_000 : 15_000
    },
  })

  const backupNowMutation = useMutation({
    mutationFn: (serviceId: string) => consoleApi.requestBackup(serviceId),
    onMutate: (serviceId) => {
      setTriggeringId(serviceId)
    },
    onSuccess: (_attempt, serviceId) => {
      void queryClient.invalidateQueries({ queryKey: ['console', 'services'] })
      toast.success('Backup queued on worker.')
      navigate(`/services/${serviceId}`)
    },
    onError: (err: Error) => {
      toast.error(err.message)
    },
    onSettled: () => {
      setTriggeringId(null)
    },
  })

  const overview = overviewQuery.data
  const services = useMemo(() => overview?.services ?? [], [overview])

  const allLabels = useMemo(() => {
    const set = new Set<string>()
    for (const s of services) {
      for (const l of s.labels) set.add(l)
    }
    return Array.from(set).sort((a, b) => a.localeCompare(b))
  }, [services])

  const counts = useMemo(
    () => ({
      All: services.length,
      Work: services.filter((s) => s.tier === 'work').length,
      'Needs attention': services.filter((s) => ATTENTION_STATUSES.has(s.status_code)).length,
    }),
    [services],
  )

  const visibleServices = useMemo(() => {
    const q = search.trim().toLowerCase()
    return services.filter((s) => {
      if (statusFilter === 'Work' && s.tier !== 'work') return false
      if (statusFilter === 'Needs attention' && !ATTENTION_STATUSES.has(s.status_code)) {
        return false
      }
      if (selectedLabel && !s.labels.includes(selectedLabel)) return false
      if (
        q &&
        !s.name.toLowerCase().includes(q) &&
        !s.worker_name.toLowerCase().includes(q) &&
        !s.scope_summary.toLowerCase().includes(q)
      ) {
        return false
      }
      return true
    })
  }, [services, statusFilter, selectedLabel, search])

  const mismatchWorkers = (overview?.workers ?? []).filter((w) => w.status === 'catalog_mismatch')

  function refresh() {
    setNowMs(Date.now())
    void queryClient.invalidateQueries({ queryKey: ['console', 'services'] })
  }

  return (
    <div className="space-y-6">
      <header className="flex flex-wrap items-start justify-between gap-4">
        <div className="space-y-1">
          <h1 className="hb-h1">Services</h1>
          <p className="text-sm hb-muted hb-tabular">
            Work and overdue services first · Times in Asia/Singapore
            {overviewQuery.dataUpdatedAt > 0 && !overviewQuery.isError
              ? ` · Updated ${formatSgtClock(overviewQuery.dataUpdatedAt)}`
              : ''}
          </p>
        </div>

        <button
          type="button"
          className="hb-btn"
          onClick={refresh}
          disabled={overviewQuery.isFetching}
        >
          <RefreshCw
            size={15}
            aria-hidden
            className={overviewQuery.isFetching ? 'hb-spin' : undefined}
          />
          <span>{overviewQuery.isFetching ? 'Refreshing…' : 'Refresh'}</span>
        </button>
      </header>

      {overviewQuery.isPending && (
        <div role="status" className="hb-surface p-6 flex items-center gap-3 text-sm hb-muted">
          <Loader2 size={17} className="hb-spin" aria-hidden />
          <span>Loading service backup status…</span>
        </div>
      )}

      {overviewQuery.isError && (
        <div role="alert" className="hb-banner hb-banner-danger">
          <div className="space-y-1">
            <strong className="block">Could not load services.</strong>
            <p className="hb-muted">
              {(overviewQuery.error as Error)?.message ||
                'Check that the control server is reachable, then retry.'}
            </p>
          </div>
          <button type="button" className="hb-btn" onClick={refresh}>
            Retry
          </button>
        </div>
      )}

      {!overviewQuery.isPending && !overviewQuery.isError && overview && (
        <>
          {overview.missing_workers.length > 0 && (
            <div role="alert" className="hb-banner hb-banner-warn">
              <div className="space-y-1">
                <strong className="flex items-center gap-2">
                  <WifiOff size={16} aria-hidden />
                  Expected host{overview.missing_workers.length > 1 ? 's have' : ' has'} never
                  reported
                </strong>
                <p className="hb-muted">
                  {overview.missing_workers.map((w) => w.display_name).join(', ')} — check that the
                  worker container is running with a valid bearer token.
                </p>
              </div>
            </div>
          )}

          {mismatchWorkers.length > 0 && (
            <div role="alert" className="hb-banner hb-banner-danger">
              <div className="space-y-1">
                <strong className="flex items-center gap-2">
                  <AlertTriangle size={16} aria-hidden />
                  Catalog mismatch on {mismatchWorkers.map((w) => w.display_name).join(', ')}
                </strong>
                <p className="hb-muted">
                  Local backups keep running on the host. Restore the original catalog or reconcile
                  applied schedules before making changes.
                </p>
              </div>
            </div>
          )}

          {overview.unscheduled_profiles.length > 0 && (
            <section aria-label="Unscheduled profiles" className="space-y-3">
              <div className="hb-banner hb-banner-action">
                <div className="space-y-1">
                  <strong className="block">
                    {overview.unscheduled_profiles.length} reported approved{' '}
                    {overview.unscheduled_profiles.length === 1 ? 'profile has' : 'profiles have'}{' '}
                    no backup schedule
                  </strong>
                  <p className="hb-muted">
                    {overview.unscheduled_profiles
                      .map((p) => `${p.display_name} (${p.worker_name})`)
                      .join(', ')}
                  </p>
                </div>
                {isOperator && !setupProfile && (
                  <button
                    type="button"
                    className="hb-btn hb-btn-primary"
                    onClick={() => setSetupProfile(overview.unscheduled_profiles[0])}
                  >
                    <Plus size={15} aria-hidden />
                    <span>Set up {overview.unscheduled_profiles[0].display_name}</span>
                  </button>
                )}
              </div>

              {setupProfile && isOperator && (
                <SetupProfilePanel
                  profile={setupProfile}
                  onClose={() => setSetupProfile(null)}
                />
              )}
            </section>
          )}

          {services.length === 0 ? (
            <section className="hb-surface p-6 space-y-2">
              <h2 className="hb-h2">No scheduled services yet</h2>
              <p className="text-sm hb-muted">
                {overview.unscheduled_profiles.length > 0
                  ? 'Select a reported approved profile above to configure its backup schedule.'
                  : 'Start a local worker with approved source profiles to register services here.'}
              </p>
            </section>
          ) : (
            <section className="space-y-4">
              <div className="hb-toolbar">
                <div className="flex flex-wrap items-center gap-3">
                  <div className="hb-chip-group" role="group" aria-label="Filter by status">
                    {(['All', 'Work', 'Needs attention'] as StatusFilter[]).map((key) => (
                      <button
                        key={key}
                        type="button"
                        className="hb-chip"
                        aria-pressed={statusFilter === key}
                        onClick={() => setStatusFilter(key)}
                      >
                        <span>{key}</span>
                        <span className="hb-tabular opacity-75">{counts[key]}</span>
                      </button>
                    ))}
                  </div>

                  {allLabels.length > 0 && (
                    <div className="hb-chip-group" role="group" aria-label="Filter by label">
                      {allLabels.map((label) => (
                        <button
                          key={label}
                          type="button"
                          className="hb-chip"
                          aria-pressed={selectedLabel === label}
                          onClick={() =>
                            setSelectedLabel((curr) => (curr === label ? null : label))
                          }
                        >
                          {label}
                        </button>
                      ))}
                    </div>
                  )}
                </div>

                <label className="relative flex items-center min-w-[14rem] max-w-xs w-full sm:w-auto">
                  <Search
                    size={15}
                    aria-hidden
                    className="pointer-events-none absolute start-3 hb-muted"
                  />
                  <input
                    type="search"
                    className="hb-input hb-input-search"
                    placeholder="Find a service"
                    aria-label="Find a service"
                    value={search}
                    onChange={(e) => setSearch(e.target.value)}
                  />
                </label>
              </div>

              {visibleServices.length === 0 ? (
                <div role="status" className="hb-surface p-6 text-center space-y-2">
                  <p className="font-medium">No services match the current filter.</p>
                  <button
                    type="button"
                    className="hb-btn"
                    onClick={() => {
                      setStatusFilter('All')
                      setSelectedLabel(null)
                      setSearch('')
                    }}
                  >
                    Clear filters
                  </button>
                </div>
              ) : (
                <div className="hb-surface hb-surface-table">
                  <table className="hb-table" aria-label="Protected services">
                    <thead>
                      <tr>
                        <th scope="col" className="w-[30%]">
                          Service &amp; scope
                        </th>
                        <th scope="col" className="w-[15%]">
                          Last verified
                        </th>
                        <th scope="col" className="w-[17%]">
                          Restore tested
                        </th>
                        <th scope="col" className="w-[14%]">
                          Next run
                        </th>
                        <th scope="col" className="w-[24%]">
                          Status &amp; action
                        </th>
                      </tr>
                    </thead>
                    <tbody>
                      {visibleServices.map((service) => {
                        const verified = service.last_verified_attempt
                        const tested = service.last_restore_tested_attempt
                        const canBackupNow =
                          isOperator &&
                          service.worker_status === 'online' &&
                          !service.profile_missing &&
                          service.status_code !== 'running'
                        return (
                          <tr key={service.service_id}>
                            <th scope="row" className="font-normal">
                              <div className="space-y-1.5">
                                <div className="flex flex-wrap items-center gap-2">
                                  <Link
                                    to={`/services/${service.service_id}`}
                                    className="hb-link text-base font-semibold text-[var(--hb-ink)] no-underline"
                                  >
                                    {service.name}
                                  </Link>
                                  {service.tier === 'work' && (
                                    <span className="hb-pill hb-pill-action">
                                      <BriefcaseBusiness size={12} aria-hidden />
                                      Work
                                    </span>
                                  )}
                                  {hostBadge(service)}
                                  {service.sync_pending && (
                                    <span className="hb-pill hb-pill-warn">Pending sync</span>
                                  )}
                                </div>
                                <p className="text-sm hb-muted leading-snug">
                                  {service.scope_summary}
                                </p>
                                {service.labels.length > 0 && (
                                  <div className="flex flex-wrap gap-1.5 pt-0.5">
                                    {service.labels.map((label) => (
                                      <span key={label} className="hb-label-tag">
                                        {label}
                                      </span>
                                    ))}
                                  </div>
                                )}
                              </div>
                            </th>

                            <td>
                              <span className="hb-cell-label">Last verified</span>
                              {verified ? (
                                <div className="space-y-0.5 hb-tabular">
                                  <div className="flex items-center gap-1.5 font-semibold">
                                    <CheckCircle2
                                      size={15}
                                      aria-hidden
                                      className="text-[var(--hb-good)] shrink-0"
                                    />
                                    <span>
                                      {formatRelativeAge(
                                        verified.cut_time || verified.finished_at,
                                        nowMs,
                                      )}
                                    </span>
                                  </div>
                                  <div className="text-xs hb-muted">
                                    {formatSgtShort(verified.cut_time || verified.finished_at)}
                                  </div>
                                  <div className="text-xs hb-muted">Worker readback</div>
                                </div>
                              ) : (
                                <div className="flex items-center gap-1.5 hb-muted">
                                  <CircleDashed size={15} aria-hidden />
                                  <span>No verified copy</span>
                                </div>
                              )}
                            </td>

                            <td>
                              <span className="hb-cell-label">Restore tested</span>
                              {tested ? (
                                <div className="space-y-0.5 hb-tabular">
                                  <div className="flex items-center gap-1.5 font-semibold">
                                    <ShieldCheck
                                      size={15}
                                      aria-hidden
                                      className="text-[var(--hb-good)] shrink-0"
                                    />
                                    <span>{formatSgtShort(tested.restore_tested_at)}</span>
                                  </div>
                                  <div className="text-xs hb-muted">
                                    {service.latest_verified_is_restore_tested
                                      ? 'Matches latest verified copy'
                                      : `Earlier copy (${formatSgtShort(tested.cut_time || tested.finished_at)})`}
                                  </div>
                                </div>
                              ) : (
                                <div className="flex items-center gap-1.5 hb-muted">
                                  <CircleDashed size={15} aria-hidden />
                                  <span>No restore test</span>
                                </div>
                              )}
                            </td>

                            <td>
                              <span className="hb-cell-label">Next run</span>
                              {service.enabled && service.next_runs.length > 0 ? (
                                <div className="space-y-0.5 hb-tabular">
                                  <div className="flex items-center gap-1.5 font-medium">
                                    <Clock size={14} aria-hidden className="hb-muted shrink-0" />
                                    <span>{formatSgtShort(service.next_runs[0])}</span>
                                  </div>
                                  {service.schedule_cron && (
                                    <div className="hb-mono hb-muted text-xs">
                                      {service.schedule_cron}
                                    </div>
                                  )}
                                </div>
                              ) : (
                                <span className="hb-muted">
                                  {service.enabled
                                    ? 'Not scheduled'
                                    : service.sync_pending
                                      ? 'Pause pending — backups may continue'
                                      : 'Paused'}
                                </span>
                              )}
                            </td>

                            <td>
                              <span className="hb-cell-label">Status &amp; action</span>
                              <div className="space-y-2">
                                <span className={statusPillClass(service.status_code)}>
                                  {service.status_label}
                                </span>
                                <p className="text-xs hb-muted leading-snug">
                                  {service.status_detail}
                                </p>
                                <div className="flex flex-wrap items-center gap-2 pt-0.5">
                                  {canBackupNow && (
                                    <button
                                      type="button"
                                      className="hb-btn hb-btn-primary"
                                      disabled={triggeringId === service.service_id}
                                      onClick={() => backupNowMutation.mutate(service.service_id)}
                                    >
                                      {triggeringId === service.service_id ? (
                                        <>
                                          <Loader2 size={14} className="hb-spin" aria-hidden />
                                          Starting…
                                        </>
                                      ) : (
                                        <>
                                          <Play size={14} aria-hidden />
                                          Back up now
                                        </>
                                      )}
                                    </button>
                                  )}
                                  <Link
                                    to={`/services/${service.service_id}`}
                                    className="hb-btn"
                                  >
                                    Open
                                  </Link>
                                </div>
                              </div>
                            </td>
                          </tr>
                        )
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </section>
          )}
        </>
      )}
    </div>
  )
}
