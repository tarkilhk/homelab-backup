import { Activity, CalendarClock, Rocket, ShieldCheck, Puzzle } from 'lucide-react'
import { useEffect, useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import AppCard from '../components/ui/AppCard'
import { Link, useNavigate } from 'react-router-dom'
import StatCard from '../components/StatCard'
import { api, type TargetProtectionSummary } from '../api/client'
import { formatLocalDateTime } from '../lib/dates'
import { Button } from '../components/ui/button'

function overdueDescription(consecutiveFailures: number): string {
  if (consecutiveFailures === 1) {
    return '1 attempt failed since the last valid backup.'
  }
  if (consecutiveFailures > 1) {
    return `${consecutiveFailures} consecutive attempts failed since the last valid backup.`
  }
  return 'A scheduled backup was due, but no newer valid backup was created.'
}

const repositoryWarnings = new Map([
  ['never_observed', 'No repository scan yet'],
  ['stale', 'Repository scan is stale'],
  ['absent', 'Repository missing'],
  ['wrong', 'Wrong repository'],
  ['full', 'Repository full'],
  ['read_only', 'Read-only repository'],
  ['unreadable', 'Repository unreadable'],
  ['timeout', 'Repository scan timed out'],
  ['error', 'Repository scan failed'],
])

function ProtectionStatus({ target, now, refresh }: {
  target: TargetProtectionSummary
  now: number
  refresh: () => void
}) {
  const { gap_reason: reason, latest_success: backup, latest_attempt: attempt } = target
  const review = (
    <Link className="block font-medium underline underline-offset-2" to="/runs" state={{ openRunId: attempt?.run_id }}>
      {attempt ? 'Review last run' : 'Review runs'}
    </Link>
  )
  const observed = target.observed_at && Number.isFinite(Date.parse(target.observed_at))
    ? target.observed_at : null
  const storageWarning = target.evidence_status === 'ok' && observed
    ? null : repositoryWarnings.get(target.evidence_status) ?? 'Evidence unavailable'
  const guidance = target.next_action?.trim()
  let label = storageWarning ?? 'Evidence unavailable'
  let detail = guidance || 'Check the repository mount and the latest scan.'
  let action = review
  let warning = true

  switch (reason) {
    case 'not_scheduled':
      label = 'Not scheduled'
      detail = 'No active job covers this target.'
      action = <Link className="block font-medium underline underline-offset-2" to={`/targets/${target.target_id}/jobs`}>Set up a schedule</Link>
      break
    case 'never_succeeded':
      label = 'No verified backup'
      detail = guidance || 'Check the target configuration and verify the backup files.'
      action = <Link className="block font-medium underline underline-offset-2" to={`/targets/${target.target_id}/jobs`}>Review jobs</Link>
      break
    case 'scheduled_backup_missing':
      label = 'Backup overdue'
      detail = overdueDescription(target.consecutive_failures)
      break
    case 'evidence_unavailable':
      break
    case null:
      if (
        !storageWarning && observed && backup && backup.artifact_bytes > 0
        && Date.parse(backup.finished_at) <= Date.parse(observed)
        && target.covering_jobs.length && target.next_run_at && Number.isFinite(Date.parse(target.next_run_at))
      ) {
        if (Date.parse(target.next_run_at) > now) {
          warning = false
          label = 'Backup recorded'
          detail = guidance || ''
          break
        }
        label = 'Schedule information is stale'
        detail = 'The reported next run has passed. Check for a newer result.'
        action = <button type="button" className="font-medium underline underline-offset-2" onClick={refresh}>Refresh protection</button>
      }
  }

  return (
    <div className="max-w-64 space-y-1">
      <strong className={warning ? 'text-red-700 dark:text-red-400' : 'font-medium'}>{label}</strong>
      {detail && <p className="text-xs text-muted-foreground">{detail}</p>}
      {storageWarning && storageWarning !== label && (
        <p className="text-xs font-medium text-red-700 dark:text-red-400">{storageWarning}</p>
      )}
      {guidance && guidance !== detail && <p className="text-xs text-muted-foreground">{guidance}</p>}
      {observed && (
        <p className="text-xs text-muted-foreground">
          Repository check <time dateTime={observed}>{formatLocalDateTime(observed)}</time>
        </p>
      )}
      {action}
    </div>
  )
}

export default function DashboardPage() {
  const navigate = useNavigate()
  // Age the schedule displayed in an open tab without polling the repository.
  const [now, setNow] = useState(Date.now)
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 60_000)
    return () => window.clearInterval(timer)
  }, [])
  const targetsQuery = useQuery({ queryKey: ['targets'], queryFn: api.listTargets })
  const targets = targetsQuery.data
  const { data: jobs } = useQuery({ queryKey: ['jobs'], queryFn: api.listJobs })
  const { data: plugins } = useQuery({ queryKey: ['plugins'], queryFn: api.listPlugins })
  const {
    data: protection,
    isLoading: protectionLoading,
    isError: protectionError,
    refetch: retryProtection,
    isFetching: refreshingProtection,
  } = useQuery({
    queryKey: ['protection'],
    queryFn: api.listProtection,
  })

  const reportedIds = new Set(protection?.map((item) => item.target_id))
  const missing = targets?.filter((target) => !reportedIds.has(target.id)) ?? []
  const pending = protectionLoading || targetsQuery.isPending
  const unavailable = protectionError || targetsQuery.isError

  const { data: runs24 } = useQuery({
    queryKey: ['runs', 'last24h'],
    queryFn: () => {
      const end = new Date()
      const since = new Date(end.getTime() - 24 * 60 * 60 * 1000)
      return api.listRuns({ start_date: since.toISOString(), end_date: end.toISOString() })
    },
  })

  // Recent runs (latest N)
  const RECENT_RUNS_LIMIT = 5
  const { data: recentRuns, isError: historyError, isPending: loadingHistory } = useQuery({ queryKey: ['runs', 'recent'], queryFn: () => api.listRuns() })
  const topRecentRuns = useMemo(() => (recentRuns ?? []).slice(0, RECENT_RUNS_LIMIT), [recentRuns])

  // Upcoming jobs (next N from scheduler)
  const UPCOMING_JOBS_LIMIT = 5
  const { data: upcomingAll, isError: scheduleError, isPending: loadingSchedule } = useQuery({ queryKey: ['jobs', 'upcoming'], queryFn: api.upcomingJobs })
  const upcoming = useMemo(() => (upcomingAll ?? []).slice(0, UPCOMING_JOBS_LIMIT), [upcomingAll])

  const metrics = useMemo(() => {
    const targetsCount = targets?.length ?? undefined
    const jobsCount = jobs?.length ?? undefined
    const runsCount = runs24?.length ?? undefined
    const successCount = runs24?.filter((r) => r.status === 'success').length ?? 0
    const totalRuns = runs24?.length ?? 0
    const successRate = totalRuns > 0 ? Math.round((successCount / totalRuns) * 100) : undefined
    const pluginsCount = plugins?.length ?? undefined
    return { targetsCount, jobsCount, runsCount, successRate, pluginsCount }
  }, [targets, jobs, runs24, plugins])

  return (
    <div className="space-y-6">
      <div className="relative overflow-hidden rounded-2xl p-6 border surface-card">
        <h1 className="text-2xl font-semibold">Dashboard</h1>
        <p className="text-sm text-muted-foreground">Overview of your homelab backups.</p>
      </div>
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-5">
        <StatCard label="Plugins" value={metrics.pluginsCount ?? '—'} icon={Puzzle} />
        <StatCard label="Targets" value={metrics.targetsCount ?? '—'} icon={Rocket} onClick={() => navigate('/targets')} />
        <StatCard label="Jobs" value={metrics.jobsCount ?? '—'} icon={CalendarClock} onClick={() => navigate('/jobs')} />
        <StatCard label="Runs (24h)" value={metrics.runsCount ?? '—'} icon={Activity} onClick={() => navigate('/runs')} />
        <StatCard label="Run success (24h)" value={metrics.successRate != null ? `${metrics.successRate}%` : '—'} icon={ShieldCheck} onClick={() => navigate('/runs')} />
      </div>
      <AppCard>
        <div className="mb-4">
          <h2 className="text-lg font-semibold">Backup protection</h2>
          <p className="text-sm text-muted-foreground">
            Check schedule gaps and the last recorded backup. A successful run alone cannot prove recovery.
          </p>
        </div>
        {pending && <p className="text-sm text-muted-foreground">Loading protection facts…</p>}
        {!pending && (unavailable || missing.length > 0) && (
          <div role="alert" className="mb-4 flex flex-wrap items-center justify-between gap-3 rounded-lg border border-red-500/40 p-3 text-sm">
            <div className="min-w-0">
              <p className="font-medium">
                {unavailable ? 'Protection facts could not be loaded.' : `Protection evidence missing for ${missing.map((target) => target.name).join(', ')}.`}
              </p>
              <p className="text-muted-foreground">Check the API and repository scan, then retry.</p>
            </div>
            <Button
              type="button"
              variant="outline"
              disabled={refreshingProtection || targetsQuery.isFetching}
              onClick={() => { void targetsQuery.refetch(); void retryProtection() }}
            >
              Retry
            </Button>
          </div>
        )}
        {!pending && !unavailable && !targets?.length && !protection?.length && (
          <p className="text-sm text-muted-foreground">No targets configured.</p>
        )}
        {!pending && !protectionError && !!protection?.length && (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[1080px] text-left text-sm">
              <thead className="border-b text-xs uppercase tracking-wide text-muted-foreground">
                <tr>
                  <th className="pb-2 pr-4 font-medium">Target</th>
                  <th className="pb-2 pr-4 font-medium">Status and next step</th>
                  <th className="pb-2 pr-4 font-medium">Schedule</th>
                  <th className="pb-2 pr-4 font-medium">Last attempt</th>
                  <th className="pb-2 pr-4 font-medium">Last recorded backup</th>
                  <th className="pb-2 pr-4 font-medium">Next run</th>
                  <th className="pb-2 pr-4 text-center font-medium">Failures</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border">
                {protection.map((target) => (
                  <tr key={target.target_id} className="align-top">
                    <td className="py-3 pr-4">
                      <button
                        type="button"
                        className="text-left font-medium hover:text-[hsl(var(--accent))]"
                        onClick={() => navigate('/targets')}
                      >
                        {target.target_name}
                      </button>
                      <div className="text-xs text-muted-foreground">{target.plugin_name ?? 'No plugin'}</div>
                    </td>
                    <td className="py-3 pr-4">
                      <ProtectionStatus target={target} now={now} refresh={() => void retryProtection()} />
                    </td>
                    <td className="py-3 pr-4">
                      {target.covering_jobs.length ? (
                        <div className="space-y-1">
                          {target.covering_jobs.map((job) => (
                            <button
                              type="button"
                              key={job.job_id}
                              className="block text-left hover:text-[hsl(var(--accent))]"
                              onClick={() => navigate('/jobs', { state: { openJobId: job.job_id } })}
                            >
                              {job.name}
                            </button>
                          ))}
                        </div>
                      ) : (
                        <span className="text-muted-foreground">—</span>
                      )}
                    </td>
                    <td className="py-3 pr-4">
                      {target.latest_attempt ? (
                        <>
                          <div className="capitalize">{target.latest_attempt.status}</div>
                          <div className="text-xs text-muted-foreground">
                            {formatLocalDateTime(target.latest_attempt.started_at)}
                          </div>
                        </>
                      ) : (
                        <span className="text-muted-foreground">Never</span>
                      )}
                    </td>
                    <td className="py-3 pr-4">
                      {target.latest_success
                        ? formatLocalDateTime(target.latest_success.finished_at)
                        : <span className="text-muted-foreground">No evidence</span>}
                    </td>
                    <td className="py-3 pr-4 tabular-nums">
                      {target.next_run_at ? formatLocalDateTime(target.next_run_at) : '—'}
                    </td>
                    <td className="py-3 pr-4 text-center font-mono tabular-nums">
                      {target.consecutive_failures}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </AppCard>
      <div className="grid gap-6 lg:grid-cols-2">
        <AppCard title="Recent Runs" description={`Last ${RECENT_RUNS_LIMIT} runs`} onTitleClick={() => navigate('/runs')}>
          {historyError ? (
            <p className="text-sm">Run history unavailable. Check the API and reload the dashboard.</p>
          ) : loadingHistory ? (
            <p className="text-sm text-muted-foreground">Loading run history…</p>
          ) : topRecentRuns.length === 0 ? (
            <div className="text-sm text-muted-foreground">No recent runs.</div>
          ) : (
            <ul className="divide-y divide-border">
              {topRecentRuns.map((r) => (
                <li key={r.id} className="py-3 flex items-center justify-between text-sm cursor-pointer" onClick={() => navigate('/runs', { state: { openRunId: r.id } })}>
                  <div className="flex items-center gap-3 min-w-0">
                    <div className={
                      'h-2.5 w-2.5 rounded-full ' +
                      (r.status === 'success' ? 'bg-green-500' : r.status === 'failed' ? 'bg-red-500' : 'bg-yellow-500')
                    } />
                    <div className="flex-1 min-w-0">
                      <div className="truncate font-medium">{r.job?.name ?? `Job ${r.job_id}`}</div>
                      <div className="text-muted-foreground">{formatLocalDateTime(r.started_at)}</div>
                    </div>
                  </div>
                  <span className={
                    'ml-4 shrink-0 rounded-full px-2 py-0.5 text-xs ' +
                    (r.status === 'success' ? 'bg-green-500/10 text-green-500' : r.status === 'failed' ? 'bg-red-500/10 text-red-500' : 'bg-yellow-500/10 text-yellow-500')
                  }>
                    {r.status}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </AppCard>
        <AppCard title="Upcoming Jobs" description={`Next ${UPCOMING_JOBS_LIMIT} scheduled jobs`} onTitleClick={() => navigate('/jobs')}>
          {scheduleError ? (
            <p className="text-sm">Upcoming schedule unavailable. Check the scheduler and reload the dashboard.</p>
          ) : loadingSchedule ? (
            <p className="text-sm text-muted-foreground">Loading upcoming jobs…</p>
          ) : upcoming.length > 0 ? (
            <ul className="divide-y divide-border">
              {upcoming.map((u) => (
                <li key={u.job_id} className="py-3 flex items-center justify-between text-sm cursor-pointer" onClick={() => navigate(`/jobs`, { state: { openJobId: u.job_id } })}>
                  <div className="truncate font-medium">{u.name}</div>
                  <span
                    className="ml-4 shrink-0 rounded-full border border-[hsl(var(--accent)/.35)] bg-[hsl(var(--accent)/.12)] text-[hsl(var(--accent))] px-2 py-0.5 text-xs font-mono tabular-nums"
                  >
                    {formatLocalDateTime(u.next_run_at)}
                  </span>
                </li>
              ))}
            </ul>
          ) : (
            <div className="text-sm text-muted-foreground">No upcoming jobs reported.</div>
          )}
        </AppCard>
      </div>
    </div>
  )
}
