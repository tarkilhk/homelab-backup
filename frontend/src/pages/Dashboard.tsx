import { BriefcaseBusiness, CheckCircle2, CircleDashed, RefreshCw, Search, TriangleAlert } from 'lucide-react'
import { useEffect, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useNavigate } from 'react-router-dom'
import AppCard from '../components/ui/AppCard'
import StatCard from '../components/StatCard'
import { api, type TargetProtectionSummary as Target } from '../api/client'
import { formatLocalDateTime, formatLocalDateTimeShort, parsePossiblyNaiveUtc } from '../lib/dates'
import { Button } from '../components/ui/button'
import '../styles/dashboard.css'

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

function past(value: string | null, now: number) {
  if (!value) return null
  const time = parsePossiblyNaiveUtc(value).getTime()
  return time <= now ? time : null
}

function age(time: number, now: number) {
  const m = Math.floor((now - time) / 60000)
  if (m < 1) return 'Just now'
  if (m < 60) return m + 'm ago'
  if (m < 1440) return Math.floor(m / 60) + 'h ago'
  return Math.floor(m / 1440) + 'd ago'
}

function progress(t: Target, now: number) {
  const receipt = t.evidence_status === 'receipt_only'
  const observed = past(t.observed_at, now)
  const scan = observed != null && ['ok', 'full', 'read_only'].includes(t.evidence_status)
  const exported = past(t.latest_export_at, now)
  const checked = past(t.last_verification_at, now)
  const cut = past(t.latest_verified_at, now)
  const file = t.latest_success
  const verified = cut != null && checked != null && checked >= cut && t.latest_verified_target_run_id &&
    (receipt || (scan && file && file.artifact_bytes > 0 && file.target_run_id === t.latest_verified_target_run_id &&
      past(file.finished_at, now) === cut && checked === observed)) ? cut : null
  const tested = t.last_restore_target_run_id ? past(t.last_restore_test_at, now) : null
  const proof = past(t.verified_backup_tested_at, now)
  const testedLatest = tested != null && verified != null && proof != null && proof >= verified && proof <= tested
  const mostRecentTestMatches = testedLatest && t.last_restore_target_run_id === t.latest_verified_target_run_id
  const failed = ['failed', 'partial'].includes(t.latest_attempt?.status ?? '')
  const waiting = exported != null && (verified == null || exported > verified)
  const warning = t.evidence_status === 'ok' && scan ? null :
    receipt && verified != null ? 'Current availability unknown' :
    repositoryWarnings.get(t.evidence_status) ?? 'Evidence unavailable'
  const next = t.next_run_at ? parsePossiblyNaiveUtc(t.next_run_at).getTime() : NaN
  let label = warning ?? 'Evidence unavailable'
  let detail = t.next_action || 'Check the repository mount and the latest scan.'
  let stale = false
  let recorded = false
  switch (t.gap_reason) {
    case 'not_scheduled':
      label = 'Not scheduled'
      detail = t.next_action || 'No active job covers this target.'
      break
    case 'never_succeeded':
      label = 'No verified backup'
      detail = t.next_action || 'Check the target configuration and verify the backup files.'
      break
    case 'scheduled_backup_missing':
      label = 'Backup overdue'
      detail = overdueDescription(t.consecutive_failures)
      break
    case null:
      if (!warning && verified != null && t.covering_jobs.length && Number.isFinite(next)) {
        stale = next <= now
        if (stale) {
          label = 'Schedule information is stale'
          detail = 'The reported next run has passed. Check for a newer result.'
        } else if (t.latest_export_rejected) {
          label = ''
        } else if (waiting) {
          label = 'Awaiting verification'
          detail = 'Check the next repository scan.'
        } else {
          recorded = true
          label = 'Backup recorded'
          detail = testedLatest ? '' : 'Test this backup in isolation.'
        }
      }
  }
  const attention = failed || !recorded
  return { observed, exported, verified, tested, checked, testedLatest, mostRecentTestMatches, proof,
    receipt, warning, failed, label, detail, stale, attention, recorded }
}

function Evidence({ label, time, now, note, empty, highlight }: {
  label: string, time: number | null, now: number, note?: string, empty: string, highlight?: boolean
}) {
  return <td>
    <span className="step-label">{label}</span>
    <div className="flex items-center gap-1.5">
      {time != null ? <CheckCircle2 aria-hidden size={16} className="shrink-0 text-[var(--good)]" />
        : <CircleDashed aria-hidden size={16} className="shrink-0 text-muted-foreground" />}
      {time != null ? <time className={highlight ? 'font-semibold' : ''} dateTime={new Date(time).toISOString()}>
        {age(time, now)}
      </time> : <span className="text-muted-foreground">{empty}</span>}
    </div>
    {time != null && <div className="stamp">{formatLocalDateTimeShort(time)}</div>}
    {note && <div className="mt-1 text-xs text-muted-foreground">{note}</div>}
  </td>
}

function ServiceRow({ target: t, facts: f, now, refresh }: {
  target: Target, facts: ReturnType<typeof progress>, now: number, refresh: () => void
}) {
  const attempt = t.latest_attempt
  const jobs = t.gap_reason === 'not_scheduled' || (t.gap_reason === 'never_succeeded' && !f.failed)
  return <tr>
    <th scope="row" className="font-normal">
      {t.work && <span className="work"><BriefcaseBusiness size={13} aria-hidden />Work</span>}
      <Link to="/targets" className="block font-semibold text-base">{t.target_name}</Link>
      {t.covering_jobs.map(job => <Link key={job.job_id} to="/jobs" state={{ openJobId: job.job_id }}
        className="block text-muted-foreground">{job.name}</Link>)}
      {t.next_run_at && <div className="stamp">Next {formatLocalDateTimeShort(t.next_run_at)}</div>}
      <details className="mt-1 text-xs text-muted-foreground">
        <summary className="cursor-pointer py-1">Run details</summary>
        <p>{t.plugin_name ?? 'No plugin'}</p>
        <p>{attempt ? 'Last attempt · ' + attempt.status + ' · ' + formatLocalDateTime(attempt.started_at) : 'No attempts'}</p>
        <p>Consecutive failures <span>{t.consecutive_failures}</span></p>
        {f.observed != null && <p>Repository check <time dateTime={t.observed_at!}>{formatLocalDateTime(f.observed)}</time></p>}
        {f.verified != null && <p>Verified {formatLocalDateTime(f.checked!)}</p>}
      </details>
    </th>
    <Evidence label="Exported" time={f.exported} now={now} empty="No record" />
    <Evidence label="Verified backup" time={f.verified} now={now} highlight
      empty={f.warning ? 'Unavailable' : t.latest_export_rejected ? 'Rejected' : f.exported != null ? 'Pending' : 'No record'}
      note={f.receipt && f.verified != null ? 'Worker readback' : undefined} />
    <Evidence label="Restore tested" time={f.tested} now={now} empty={t.last_restore_test_at ? 'Unavailable' : 'No test recorded'}
      note={f.tested == null ? undefined : f.mostRecentTestMatches ? 'Latest verified backup' : f.verified == null ? 'Historical test' : 'Earlier backup'} />
    <td className="next-step">
      {f.failed && <strong className="flex items-start gap-1.5 text-[var(--danger)]">
        <TriangleAlert size={16} className="mt-0.5 shrink-0" aria-hidden />
        <span>{attempt?.message || 'Latest backup failed'}</span>
      </strong>}
      {attempt?.status === 'running' && <strong>Backup in progress</strong>}
      {t.latest_export_rejected && <strong className="text-[var(--danger)]">Latest export failed verification</strong>}
      {f.label && (!f.failed || !f.recorded) &&
        <strong className={f.attention ? 'text-[var(--warn)]' : 'text-[var(--good)]'}>{f.label}</strong>}
      {f.warning && f.warning !== f.label && <p className="text-[var(--warn)]">{f.warning}</p>}
      {f.detail && (!f.failed || !f.recorded) && <p>{f.detail}</p>}
      {f.testedLatest && !f.mostRecentTestMatches && <p>Latest verified backup tested {formatLocalDateTimeShort(f.proof)}</p>}
      {t.next_action && f.detail !== t.next_action && <p>{t.next_action}</p>}
      {f.stale ? <button onClick={refresh}>Refresh protection</button> :
        jobs ? <Link to={'/targets/' + t.target_id + '/jobs'}>{t.gap_reason === 'not_scheduled' ? 'Set up a schedule' : 'Review jobs'}</Link> :
        <Link to="/runs" state={{ openRunId: attempt?.run_id }}>{attempt ? 'Review last run' : 'Review runs'}</Link>}
    </td>
  </tr>
}

export default function DashboardPage() {
  const navigate = useNavigate()
  const client = useQueryClient()
  const [now, setNow] = useState(Date.now)
  const [search, setSearch] = useState('')
  const [filter, setFilter] = useState('All')
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 60_000)
    return () => window.clearInterval(timer)
  }, [])
  const targetsQuery = useQuery({ queryKey: ['targets'], queryFn: api.listTargets })
  const targets = targetsQuery.data
  const { data: jobs } = useQuery({ queryKey: ['jobs'], queryFn: api.listJobs })
  const { data: plugins } = useQuery({ queryKey: ['plugins'], queryFn: api.listPlugins })
  const summary = useQuery({
    queryKey: ['protection'], queryFn: api.listProtection, refetchInterval: 60_000,
  })
  const { data: protection, isError: protectionError } = summary
  function refresh() {
    setNow(Date.now())
    void client.invalidateQueries({ type: 'active' })
  }
  const reportedIds = new Set(protection?.map((item) => item.target_id))
  const missing = targets?.filter((target) => !reportedIds.has(target.id)) ?? []
  const pending = summary.isPending || targetsQuery.isPending
  const unavailable = protectionError || targetsQuery.isError

  const { data: runs24 } = useQuery({
    queryKey: ['runs', 'last24h'],
    queryFn: () => {
      const end = new Date()
      const since = new Date(end.getTime() - 24 * 60 * 60 * 1000)
      return api.listRuns({ start_date: since.toISOString(), end_date: end.toISOString() })
    },
  })

  const recent = useQuery({ queryKey: ['runs', 'recent'], queryFn: () => api.listRuns() })
  const schedule = useQuery({ queryKey: ['jobs', 'upcoming'], queryFn: api.upcomingJobs })
  const successCount = runs24?.filter(r => r.status === 'success').length ?? 0
  const updated = Math.max(now, summary.dataUpdatedAt)
  const all = (protection ?? []).map(target => ({ target, facts: progress(target, updated) }))
    .sort((a, b) => Number(b.target.work) - Number(a.target.work) || Number(b.facts.attention) - Number(a.facts.attention))
  const views = {
    All: all,
    Work: all.filter(row => row.target.work),
    'Needs attention': all.filter(row => row.facts.attention),
    'Untested': all.filter(row => !row.facts.testedLatest),
  }
  const shown = views[filter as keyof typeof views].filter(({ target }) =>
    target.target_name.toLowerCase().includes(search.toLowerCase().trim()))

  return <div className="space-y-5">
    <header className="flex flex-wrap items-center justify-between gap-3">
      <div>
        <h1 className="text-[26px] sm:text-3xl font-semibold tracking-tight">Backup protection</h1>
        <p className="mt-1 text-sm text-muted-foreground">Work services first · Times in {Intl.DateTimeFormat().resolvedOptions().timeZone}</p>
      </div>
      <div className="flex items-center gap-3">
        {!!summary.dataUpdatedAt && !protectionError && <span className="text-sm text-muted-foreground">
          Updated {formatLocalDateTime(summary.dataUpdatedAt).slice(-8)}
        </span>}
        <Button variant="outline" className="gap-2 surface-card" onClick={refresh} disabled={summary.isFetching}>
          <RefreshCw size={15} />Refresh
        </Button>
      </div>
    </header>
    {pending && <p role="status">Loading protection facts…</p>}
    {!pending && (unavailable || missing.length > 0) &&
      <div role="alert" className="flex flex-wrap justify-between gap-3 rounded-lg border border-red-500/40 p-4 text-sm wrap-anywhere">
        <div>
          <strong>{unavailable ? 'Protection facts could not be loaded.' : 'Protection evidence missing for ' + missing.map(t => t.name).join(', ') + '.'}</strong>
          <p>Check the API and repository scan, then retry.</p>
        </div>
        <Button variant="outline" disabled={summary.isFetching || targetsQuery.isFetching} onClick={refresh}>Retry</Button>
      </div>}
    {!pending && !unavailable && !targets?.length && !protection?.length &&
      <section className="surface-card p-6 rounded-xl border">
        <h2 className="font-semibold mb-3">No targets configured.</h2>
        <Button asChild><Link to="/targets">Add a target</Link></Button>
      </section>}
    {!pending && !protectionError && !!protection?.length && <section className="protection">
      <div className="tools">
        <div role="group" aria-label="Filter services">
          {Object.entries(views).map(([name, rows]) =>
            <button key={name} aria-pressed={name === filter} onClick={() => setFilter(name)}>
              {name} <span>{rows.length}</span>
            </button>)}
        </div>
        <label className="flex items-center gap-2 border rounded-lg px-3 text-sm surface-card">
          <Search size={16} aria-hidden className="text-muted-foreground" />
          <input type="search" className="h-10 min-w-0 w-full" placeholder="Find a service" aria-label="Find a service"
            value={search} onChange={event => setSearch(event.target.value)} />
        </label>
      </div>
      {shown.length ? <table aria-label="Service recovery evidence">
        <thead><tr>{['Service & schedule', 'Exported', 'Verified backup', 'Restore tested', 'Status & next step'].map(title =>
          <th scope="col" key={title}>{title}</th>)}</tr></thead>
        <tbody>{shown.map(row => <ServiceRow key={row.target.target_id} {...row} now={updated} refresh={refresh} />)}</tbody>
      </table> : <p role="status" className="p-6 text-center">No matching services.</p>}
    </section>}
    <h2 className="text-xl font-semibold tracking-tight pt-3">Activity</h2>
    <div className="grid grid-cols-2 gap-4 sm:grid-cols-5 border-y py-4">
      <StatCard label="Targets" value={targets?.length ?? '—'} to="/targets" />
      <StatCard label="Jobs" value={jobs?.length ?? '—'} to="/jobs" />
      <StatCard label="Plugins" value={plugins?.length ?? '—'} />
      <StatCard label="Runs (24h)" value={runs24?.length ?? '—'} to="/runs" />
      <StatCard label="Run success (24h)" value={runs24?.length ? Math.round(successCount / runs24.length * 100) + '%' : '—'} to="/runs" />
    </div>
    <div className="grid gap-5 lg:grid-cols-2">
      <AppCard title="Recent Runs" onTitleClick={() => navigate('/runs')}>
        {recent.isError ? 'Run history unavailable. Check the API and reload the dashboard.' :
          recent.isPending ? 'Loading run history…' : !recent.data.length ? 'No recent runs.' :
          recent.data.slice(0, 5).map(r => <Link key={r.id} to="/runs" state={{ openRunId: r.id }} className="activity">
            <span>{r.job?.name ?? r.display_job_name}<small>{formatLocalDateTime(r.started_at)}</small></span>
            <span className={r.status === 'failed' ? 'text-[var(--danger)]' : ''}>{r.status}</span>
          </Link>)}
      </AppCard>
      <AppCard title="Upcoming Jobs" onTitleClick={() => navigate('/jobs')}>
        {schedule.isError ? 'Upcoming schedule unavailable. Check the scheduler and reload the dashboard.' :
          schedule.isPending ? 'Loading upcoming jobs…' : !schedule.data.length ? 'No upcoming jobs reported.' :
          schedule.data.slice(0, 5).map(job => <Link key={job.job_id} to="/jobs" state={{ openJobId: job.job_id }} className="activity">
            {job.name}<small>{formatLocalDateTimeShort(job.next_run_at)}</small>
          </Link>)}
      </AppCard>
    </div>
  </div>
}
