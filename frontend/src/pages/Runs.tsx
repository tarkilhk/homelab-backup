import '../styles/operations.css'
import { useEffect, useMemo, useState, useRef, Fragment, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { ChevronRight, ChevronDown, CheckCircle2, AlertTriangle, XCircle, Clock, X } from 'lucide-react'
import { useQuery } from '@tanstack/react-query'
import { api, type RunWithJob, type TargetRun, type Target } from '../api/client'
import { formatLocalDateTime, formatLocalDateTimeShort } from '../lib/dates'
import { useLocation } from 'react-router-dom'
import AppCard from '../components/ui/AppCard'

// Use shared date utility that parses naive UTC and renders in local TZ
const formatShortDateTime = (dt?: string | null): string =>
  dt ? formatLocalDateTimeShort(dt) : '—'

// Human-readable byte size formatter (e.g., 12.3 MB)
const formatBytes = (value?: number | null): string => {
  if (value === null || value === undefined || isNaN(value)) return '—'
  const units = ['B', 'KB', 'MB', 'GB', 'TB', 'PB']
  let num = Math.max(0, value)
  let unitIdx = 0
  while (num >= 1024 && unitIdx < units.length - 1) {
    num /= 1024
    unitIdx += 1
  }
  const rounded = num >= 100 ? Math.round(num) : Math.round(num * 10) / 10
  return `${rounded} ${units[unitIdx]}`
}

const formatBytesWithRaw = (value?: number | null): string => {
  if (value === null || value === undefined || isNaN(value)) return '—'
  return `${formatBytes(value)} (${value.toLocaleString()} bytes)`
}

// Map run/target-run status to a text color class for messages
function statusTextColorClass(status?: string): string {
  switch (status) {
    case 'success':
      return 'text-green-700 dark:text-green-400'
    case 'failed':
      return 'text-red-700 dark:text-red-400'
    case 'partial':
      return 'text-amber-600'
    case 'running':
      return 'text-muted-foreground'
    default:
      return ''
  }
}

function RunStatus({ status }: { status: string }) {
  const Icon = status === 'success' ? CheckCircle2 : status === 'failed' ? XCircle
    : status === 'partial' ? AlertTriangle : Clock
  return (
    <span className={`inline-flex items-center gap-1.5 text-sm ${statusTextColorClass(status)}`}>
      <Icon className="h-4 w-4" aria-hidden="true" />{status}
    </span>
  )
}

function DetailsDialog({ title, close, children }: { title: string; close: () => void; children: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const dialog = ref.current!
    dialog.showModal()
    return () => dialog.close()
  }, [])
  return createPortal(
    <dialog
      ref={ref}
      aria-label={title}
      className="m-auto w-[min(92vw,42rem)] max-h-[90dvh] overflow-auto rounded-xl border surface-card text-foreground [overflow-wrap:anywhere] backdrop:bg-black/50"
      onCancel={close}
      onClick={(event) => { if (event.target === event.currentTarget) close() }}
    >
      <header className="sticky top-0 surface-card p-3 border-b flex items-center gap-2">
        <h2 className="font-semibold">{title}</h2>
        <button aria-label="Close" className="ml-auto p-2" onClick={close}>
          <X className="h-5 w-5" />
        </button>
      </header>
      {children}
    </dialog>,
    document.body,
  )
}

export default function RunsPage() {
  const location = useLocation() as unknown as { state?: { openRunId?: number } }
  const openRunId = location?.state?.openRunId
  const [status, setStatus] = useState<string>('')
  const [startDate, setStartDate] = useState<string>('')
  const [endDate, setEndDate] = useState<string>('')
  const [tagFilterId, setTagFilterId] = useState<number | ''>('')
  const [detailsId, setDetailsId] = useState(openRunId)
  const [visibleCount, setVisibleCount] = useState(20)

  const runsQueryKey = useMemo(
    () => ['runs', { status, startDate, endDate, tagFilterId }],
    [status, startDate, endDate, tagFilterId]
  )

  const { data, isLoading, error } = useQuery({
    queryKey: runsQueryKey,
    refetchInterval: query => query.state.data?.some(run => run.status === 'queued' || run.status === 'running') ? 2500 : false,
    queryFn: () =>
      api.listRuns({
        status: status || undefined,
        start_date: startDate ? new Date(`${startDate}T00:00:00`).toISOString() : undefined,
        end_date: endDate ? new Date(`${endDate}T23:59:59.999`).toISOString() : undefined,
        tag_id: typeof tagFilterId === 'number' ? tagFilterId : undefined,
      }),
  })

  const { data: targets } = useQuery({ queryKey: ['targets'], queryFn: api.listTargets })
  const { data: tags } = useQuery({ queryKey: ['tags'], queryFn: api.listTags })
  const targetsById = useMemo(() => {
    const map = new Map<number, Target>()
    for (const t of targets ?? []) map.set(t.id, t)
    return map
  }, [targets])

  const tagIdToName = useMemo(() => {
    const map = new Map<number, string>()
    for (const t of (tags ?? [])) map.set(t.id, t.display_name)
    return map
  }, [tags])

  const runs = (data ?? []).slice(0, visibleCount)
  const detailsRun = data?.find((run) => run.id === detailsId)
  const [expandedRunIds, setExpandedRunIds] = useState<Set<number>>(new Set())

  const toggleExpanded = (runId: number) => {
    setExpandedRunIds((prev) => {
      const next = new Set(prev)
      if (next.has(runId)) next.delete(runId)
      else next.add(runId)
      return next
    })
  }

  function isClickFromInteractive(target: EventTarget | null): boolean {
    let el = target instanceof HTMLElement ? target : null
    while (el) {
      const tag = el.tagName?.toLowerCase()
      if (tag && ['button', 'a', 'input', 'select', 'textarea', 'label', 'svg', 'path'].includes(tag)) return true
      if (el.getAttribute && el.getAttribute('role') === 'button') return true
      el = el.parentElement
    }
    return false
  }

  return (
    <div className="operations space-y-6">
      <div>
        <h1 className="text-2xl font-semibold">Past Runs</h1>
      </div>

      <AppCard>
        <div className="grid grid-cols-2 lg:grid-cols-[repeat(4,minmax(0,1fr))_auto] items-end gap-3 mb-5">
          <label className="grid gap-1">
            <span className="text-sm font-medium">Status</span>
            <select
              id="runs-status-filter"
              className="border rounded px-2 py-2 bg-background"
              value={status}
              onChange={(e) => setStatus(e.target.value)}
              aria-label="Status"
            >
              <option value="">All</option>
              <option value="queued">queued</option>
              <option value="running">running</option>
              <option value="success">success</option>
              <option value="failed">failed</option>
              <option value="partial">partial</option>
              <option value="skipped">skipped</option>
            </select>
          </label>
          <label className="grid gap-1">
            <span className="text-sm font-medium">From</span>
            <input
              id="runs-start-date"
              type="date"
              className="w-full text-sm border rounded px-2 py-2.5 bg-background"
              value={startDate}
              onChange={(e) => setStartDate(e.target.value)}
              aria-label="From"
            />
          </label>
          <label className="grid gap-1">
            <span className="text-sm font-medium">To</span>
            <input
              id="runs-end-date"
              type="date"
              className="w-full text-sm border rounded px-2 py-2.5 bg-background"
              value={endDate}
              onChange={(e) => setEndDate(e.target.value)}
              aria-label="To"
            />
          </label>
          <label className="grid gap-1">
            <span className="text-sm font-medium">Tag</span>
            <select
              id="runs-tag-filter"
              className="border rounded px-2 py-2 bg-background"
              value={tagFilterId}
              onChange={(e) => setTagFilterId(e.target.value ? Number(e.target.value) : '')}
              aria-label="Tag"
            >
              <option value="">All</option>
              {(tags ?? ([] as Array<{ id: number; display_name: string }>)).map((t) => (
                <option key={t.id} value={t.id}>{t.display_name}</option>
              ))}
            </select>
          </label>
          <button
            className="col-span-2 lg:col-span-1 text-sm font-medium underline underline-offset-2 text-accent rounded py-2 hover:bg-muted"
            title="Clear filters"
            onClick={() => { setStatus(''); setStartDate(''); setEndDate(''); setTagFilterId('') }}
          >
            Clear filters
          </button>
        </div>
        <table className="min-w-full text-sm">
          <thead className="bg-muted/50 text-left">
            <tr>
              <th className="px-4 py-2 w-10" aria-label="Expand" />
              <th className="px-4 py-2">Job</th>
              <th className="px-4 py-2">Tag</th>
              <th className="px-4 py-2">Status</th>
              <th className="px-4 py-2">Started</th>
              <th className="px-4 py-2">Finished</th>
              <th className="px-4 py-2 text-right">Details</th>
            </tr>
          </thead>
          <tbody>
            {isLoading ? (
              <tr><td className="px-4 py-3" colSpan={7}>Loading...</td></tr>
            ) : error ? (
              <tr><td className="px-4 py-3 text-red-600" colSpan={7}>{String(error)}</td></tr>
            ) : runs.length === 0 ? (
              <tr><td className="px-4 py-3" colSpan={7}>No runs yet.</td></tr>
            ) : (
              runs.map((r: RunWithJob) => (
                <Fragment key={r.id}>
                  <tr
                    className="border-t hover:bg-muted/30 cursor-pointer"
                    onClick={(e) => {
                      if (isClickFromInteractive(e.target)) return
                      toggleExpanded(r.id)
                    }}
                  >
                    <td className="row-toggle px-2 py-2">
                      <button
                        aria-label={expandedRunIds.has(r.id) ? 'Collapse' : 'Expand'}
                        aria-expanded={expandedRunIds.has(r.id)}
                        className="inline-flex h-10 w-10 items-center justify-center rounded hover:bg-muted text-[hsl(var(--accent))] cursor-pointer"
                        onClick={(e) => { e.stopPropagation(); toggleExpanded(r.id) }}
                      >
                        {expandedRunIds.has(r.id) ? (
                          <ChevronDown className="h-5 w-5" />
                        ) : (
                          <ChevronRight className="h-5 w-5" />
                        )}
                      </button>
                    </td>
                    <td className="row-title px-4 py-2">{r.display_job_name ?? (r.job?.name ?? `Job #${r.job_id}`)}</td>
                    <td data-label="Tag" className="px-4 py-2">{r.display_tag_name ?? tagIdToName.get(r.job?.tag_id as number) ?? '—'}</td>
                    <td data-label="Status" className="px-4 py-2"><RunStatus status={r.status} /></td>
                    <td data-label="Started" className="px-4 py-2">{formatShortDateTime(r.started_at)}</td>
                    <td data-label="Finished" className="px-4 py-2">{formatShortDateTime(r.finished_at)}</td>
                    <td data-label="Details" className="px-4 py-2 text-right">
                      <button
                        className="min-h-10 text-sm font-medium underline text-accent"
                        onClick={(e) => { e.stopPropagation(); setDetailsId(r.id) }}
                      >
                        View
                      </button>
                    </td>
                  </tr>
                  {expandedRunIds.has(r.id) && (
                    <ExpandedTargetRunRows runId={r.id} targetsById={targetsById} isClickFromInteractive={isClickFromInteractive} />
                  )}
                </Fragment>
              ))
            )}
          </tbody>
        </table>
        {data && data.length > visibleCount && (
          <button type="button" className="py-3 text-sm font-medium text-accent underline" onClick={() => setVisibleCount(visibleCount + 20)}>
            Show older runs
          </button>
        )}
      </AppCard>

      {detailsRun && (
        <DetailsDialog
          title={`Run #${detailsRun.id} — ${detailsRun.display_job_name ?? detailsRun.job?.name ?? detailsRun.job_id}`}
          close={() => setDetailsId(undefined)}
        >
          <div className="p-4 space-y-3">
            <div className="grid gap-3 md:grid-cols-2">
              <div>
                <div className="text-xs uppercase tracking-wide italic text-[hsl(var(--muted-foreground))]">Started</div>
                <div className="text-sm">{formatLocalDateTime(detailsRun.started_at)}</div>
              </div>
              <div>
                <div className="text-xs uppercase tracking-wide italic text-[hsl(var(--muted-foreground))]">Finished</div>
                <div className="text-sm">{detailsRun.finished_at ? formatLocalDateTime(detailsRun.finished_at) : '—'}</div>
              </div>
            </div>

            <div>
              <div className="text-xs uppercase tracking-wide italic text-[hsl(var(--muted-foreground))]">Status</div>
              <RunStatus status={detailsRun.status} />
            </div>
            <div>
              <div className="text-xs uppercase tracking-wide italic text-[hsl(var(--muted-foreground))]">Operation</div>
              <div className="text-sm capitalize">{detailsRun.operation ?? 'backup'}</div>
            </div>
            {detailsRun.message && (
              <div>
                <div className="text-xs uppercase tracking-wide italic text-[hsl(var(--muted-foreground))]">Message</div>
                <div className={`whitespace-pre-wrap ${statusTextColorClass(detailsRun.status)} text-sm`}>{detailsRun.message}</div>
              </div>
            )}
            {detailsRun.logs_text && (
              <div>
                <div className="text-xs uppercase tracking-wide italic text-[hsl(var(--muted-foreground))]">Logs</div>
                <pre className="bg-muted/40 p-3 rounded max-h-80 overflow-auto whitespace-pre-wrap text-sm">{detailsRun.logs_text}</pre>
              </div>
            )}
          </div>
        </DetailsDialog>
      )}
    </div>
  )
}

function ExpandedTargetRunRows({ runId, targetsById, isClickFromInteractive }: { runId: number; targetsById: Map<number, Target>; isClickFromInteractive: (target: EventTarget | null) => boolean }) {
  const { data, isLoading, error } = useQuery({ queryKey: ['run', runId], queryFn: () => api.getRun(runId) })
  const items = data?.target_runs ?? []
  const [detailsTr, setDetailsTr] = useState<TargetRun | null>(null)
  const [copiedToast, setCopiedToast] = useState<string | null>(null)
  async function copyTextToClipboard(text: string): Promise<boolean> {
    try {
      if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
        await navigator.clipboard.writeText(text)
        return true
      }
    } catch {
      // fall through to legacy path
    }
    try {
      const ta = document.createElement('textarea')
      ta.value = text
      ta.setAttribute('readonly', '')
      ta.style.position = 'fixed'
      ta.style.opacity = '0'
      ta.style.left = '-9999px'
      document.body.appendChild(ta)
      ta.select()
      const ok = document.execCommand('copy')
      document.body.removeChild(ta)
      return ok
    } catch {
      return false
    }
  }

  if (isLoading) {
    return (
      <tr className="bg-muted/30 border-t"><td className="row-toggle" /><td className="px-4 py-2" colSpan={6}><div className="text-xs text-gray-600">Loading target runs…</div></td></tr>
    )
  }
  if (error) {
    return (
      <tr className="bg-muted/30 border-t"><td className="row-toggle" /><td className="px-4 py-2" colSpan={6}><div className="text-xs text-red-600">{String(error)}</div></td></tr>
    )
  }
  if (items.length === 0) {
    return (
      <tr className="bg-muted/30 border-t"><td className="row-toggle" /><td className="px-4 py-2" colSpan={6}><div className="text-xs">No target runs.</div></td></tr>
    )
  }

  return (
    <>
      {items.map((tr: TargetRun, idx: number) => (
        <tr 
          key={tr.id} 
          className="bg-muted/30 border-t align-middle text-xs cursor-pointer hover:bg-muted/50"
          onClick={(e) => {
            if (isClickFromInteractive(e.target)) return
            setDetailsTr(tr)
          }}
        >
          <td className="row-toggle" />
          <td data-label="Target run" className="px-0 py-1 text-center">
            <span className="inline-flex items-center justify-center rounded-md bg-[hsl(var(--accent))] text-white text-xs font-medium px-2 py-0.5 shadow-sm min-w-[2rem]">
              {idx + 1}/{items.length}
            </span>
          </td>
          <td className="row-title px-4 py-1">{targetsById.get(tr.target_id)?.name ?? tr.target_id}</td>
          <td data-label="Status" className="px-4 py-1"><RunStatus status={tr.status} /></td>
          <td data-label="Started" className="px-4 py-1">{formatShortDateTime(tr.started_at)}</td>
          <td data-label="Finished" className="px-4 py-1">{formatShortDateTime(tr.finished_at)}</td>
          <td data-label="Details" className="px-4 py-1 text-right">
            <button
              className="min-h-10 text-sm font-medium underline text-accent"
              onClick={() => setDetailsTr(tr)}
            >
              View
            </button>
          </td>
        </tr>
      ))}

      {detailsTr && (
        <DetailsDialog
          title={`Target run #${detailsTr.id} — ${targetsById.get(detailsTr.target_id)?.name ?? detailsTr.target_id}`}
          close={() => setDetailsTr(null)}
        >
          <div className="p-4 grid gap-3 md:grid-cols-2">
            <div>
              <div className="text-xs uppercase tracking-wide italic text-[hsl(var(--muted-foreground))]">Started</div>
              <div className="text-sm">{formatLocalDateTime(detailsTr.started_at)}</div>
            </div>
            <div>
              <div className="text-xs uppercase tracking-wide italic text-[hsl(var(--muted-foreground))]">Finished</div>
              <div className="text-sm">{detailsTr.finished_at ? formatLocalDateTime(detailsTr.finished_at) : '—'}</div>
            </div>
            <div>
              <div className="text-xs uppercase tracking-wide text-[hsl(var(--muted-foreground))]">Status</div>
              <RunStatus status={detailsTr.status} />
            </div>
            <div>
              <div className="text-xs uppercase tracking-wide italic text-[hsl(var(--muted-foreground))]">Operation</div>
              <div className="text-sm capitalize">{detailsTr.operation ?? 'backup'}</div>
            </div>
            <div className="md:col-span-2">
              <div className="text-xs uppercase tracking-wide italic text-[hsl(var(--muted-foreground))]">Artifact</div>
              <div className="text-sm break-all">{detailsTr.artifact_path ?? '—'}</div>
            </div>
            <div>
              <div className="text-xs uppercase tracking-wide italic text-[hsl(var(--muted-foreground))]">Size</div>
              <div className="text-sm">{formatBytesWithRaw(detailsTr.artifact_bytes as number)}</div>
            </div>
            <div className="md:col-span-2">
              <div className="text-xs uppercase tracking-wide italic text-[hsl(var(--muted-foreground))]">SHA256</div>
              <div className="text-sm break-all">
                {detailsTr.sha256 ? (
                  <button
                    type="button"
                    className="font-mono break-all cursor-pointer underline decoration-dotted"
                    title="Click to copy SHA256"
                    onClick={async () => {
                      const ok = await copyTextToClipboard(detailsTr.sha256 as string)
                      setCopiedToast(ok ? 'sha256 copied to clipboard' : 'failed to copy sha256')
                      window.setTimeout(() => setCopiedToast(null), 1400)
                    }}
                  >
                    {detailsTr.sha256}
                  </button>
                ) : '—'}
              </div>
            </div>

            {detailsTr.message && (
              <div className="md:col-span-2">
                <div className="text-xs uppercase tracking-wide italic text-[hsl(var(--muted-foreground))]">Message</div>
                <div className={`text-sm whitespace-pre-wrap ${statusTextColorClass(detailsTr.status)}`}>{detailsTr.message}</div>
              </div>
            )}
            {detailsTr.logs_text && (
              <div className="md:col-span-2">
                <div className="text-xs uppercase tracking-wide italic text-[hsl(var(--muted-foreground))]">Logs</div>
                <pre className="bg-muted/40 p-3 rounded max-h-80 overflow-auto whitespace-pre-wrap text-sm">{detailsTr.logs_text}</pre>
              </div>
            )}
          </div>
          {copiedToast && <p role="status" className="p-4 text-sm">{copiedToast}</p>}
        </DetailsDialog>
      )}
    </>
  )
}
