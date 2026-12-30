/** Service-first console API client (Plan 026). No restore endpoints or raw credentials. */

export type ServiceTier = 'work' | 'other'
export type WorkerStatus = 'online' | 'offline' | 'never_reported' | 'catalog_mismatch'
export type AttemptKind = 'backup' | 'probe'
export type AttemptTrigger = 'scheduled' | 'manual'
export type AttemptStatus = 'queued' | 'running' | 'verified' | 'failed' | 'expired'
export type ServiceStatusCode =
  | 'healthy'
  | 'overdue'
  | 'failed'
  | 'running'
  | 'disabled'
  | 'archived'
  | 'unscheduled'
  | 'worker_offline'
  | 'worker_never_reported'
  | 'catalog_mismatch'
  | 'profile_missing'
  | 'no_verified_backup'

export type SessionInfo = {
  actor: string
  role: 'viewer' | 'operator'
}

export type AttemptView = {
  attempt_id: string
  service_id: string
  worker_id: string
  kind: AttemptKind
  trigger: AttemptTrigger
  status: AttemptStatus
  requested_at: string
  expires_at: string | null
  started_at: string | null
  cut_time: string | null
  finished_at: string | null
  verified_at: string | null
  source_version: string | null
  repository_id: string | null
  snapshot_id: string | null
  manifest_digest: string | null
  capture_id: string | null
  bytes_total: number | null
  restore_tested_at: string | null
  restore_drill_id: string | null
  error_code: string | null
  message: string | null
}

export type WorkerView = {
  worker_id: string
  display_name: string
  expected: boolean
  status: WorkerStatus
  last_seen_at: string | null
  applied_revision: number
  catalog_mismatch: boolean
}

export type UnscheduledProfileView = {
  worker_id: string
  worker_name: string
  profile_id: string
  service_id: string
  plugin_name: string
  display_name: string
  tier: ServiceTier
  scope_summary: string
  exclusions_summary: string
  recovery_note: string
}

export type ServiceSummaryView = {
  service_id: string
  source_id: string
  name: string
  tier: ServiceTier
  worker_id: string
  worker_name: string
  worker_status: WorkerStatus
  worker_last_seen_at: string | null
  profile_id: string
  plugin_name: string
  profile_missing: boolean
  scope_summary: string
  exclusions_summary: string
  recovery_note: string
  schedule_cron: string | null
  enabled: boolean
  sync_pending: boolean
  next_runs: string[]
  labels: string[]
  status_code: ServiceStatusCode
  status_label: string
  status_detail: string
  overdue_minutes: number | null
  latest_attempt: AttemptView | null
  last_verified_attempt: AttemptView | null
  last_restore_tested_attempt: AttemptView | null
  latest_verified_is_restore_tested: boolean
  retention_note: string
  retention_policy_url: string | null
  monitoring_url: string | null
  archived_at?: string | null
}

export type ActivityItemView = AttemptView & {
  service_name: string
  worker_name: string
  service_archived: boolean
}

export type ActivityResponse = {
  server_time: string
  display_timezone: string
  items: ActivityItemView[]
}

export type SettingsOverviewResponse = {
  server_time: string
  display_timezone: string
  retention_note: string
  retention_policy_url: string | null
  monitoring_url: string | null
  email_notifications_configured: boolean
  archived_services_count: number
  workers: WorkerView[]
}

export type ServicesOverviewResponse = {
  server_time: string
  display_timezone: string
  services: ServiceSummaryView[]
  unscheduled_profiles: UnscheduledProfileView[]
  missing_workers: WorkerView[]
  workers: WorkerView[]
}

export type ServiceDetailResponse = {
  server_time: string
  display_timezone: string
  service: ServiceSummaryView
  recovery_points: AttemptView[]
  attempts: AttemptView[]
}

export type ServiceCreateInput = {
  worker_id: string
  profile_id: string
  name?: string
  tier?: ServiceTier
  schedule_cron: string
  enabled?: boolean
  labels?: string[]
}

export type ServiceUpdateInput = {
  name?: string
  tier?: ServiceTier
  schedule_cron?: string
  enabled?: boolean
  labels?: string[]
}

const API_BASE = '/api/v1'
const session = new AbortController()
export const consoleSessionSignal = session.signal

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers({ 'Content-Type': 'application/json' })
  if (init?.method && init.method !== 'GET' && init.method !== 'HEAD') {
    const token = document.cookie.match(/(?:^|;\s*)__Host-hb-csrf=([^;]+)/)?.[1]
    if (token) headers.set('X-HB-CSRF', token)
  }
  const res = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers,
    mode: 'same-origin',
    redirect: 'error',
    cache: 'no-store',
    signal: consoleSessionSignal,
  })
  if (res.status === 401) {
    session.abort()
    throw Object.assign(new Error('Session expired. Sign in again.'), { status: 401 })
  }
  if (!res.ok) {
    let detail: string | undefined
    try {
      const body = (await res.json()) as { detail?: unknown }
      if (typeof body?.detail === 'string' && body.detail.length <= 200) {
        detail = body.detail
      }
    } catch {
      // Ignore non-JSON error bodies.
    }
    const message =
      res.status === 403
        ? 'Action denied. Operator permissions are required.'
        : detail || `Request failed (${res.status}).`
    throw Object.assign(new Error(message), { status: res.status })
  }
  if (res.status === 204) return undefined as unknown as T
  return (await res.json()) as T
}

export const consoleApi = {
  getSession: () => request<SessionInfo>('/session'),
  listServices: () => request<ServicesOverviewResponse>('/services'),
  createService: (payload: ServiceCreateInput) =>
    request<ServiceSummaryView>('/services', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  getServiceDetail: (serviceId: string) =>
    request<ServiceDetailResponse>(`/services/${encodeURIComponent(serviceId)}`),
  updateService: (serviceId: string, payload: ServiceUpdateInput) =>
    request<ServiceSummaryView>(`/services/${encodeURIComponent(serviceId)}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),
  requestBackup: (serviceId: string) =>
    request<AttemptView>(`/services/${encodeURIComponent(serviceId)}/backup`, {
      method: 'POST',
    }),
  requestProbe: (serviceId: string) =>
    request<AttemptView>(`/services/${encodeURIComponent(serviceId)}/probe`, {
      method: 'POST',
    }),
  archiveService: (serviceId: string) =>
    request<ServiceSummaryView>(`/services/${encodeURIComponent(serviceId)}/archive`, {
      method: 'POST',
    }),
  listActivity: (params?: {
    status?: string
    worker_id?: string
    service_id?: string
    include_archived?: boolean
  }) => {
    const search = new URLSearchParams()
    if (params?.status) search.set('status', params.status)
    if (params?.worker_id) search.set('worker_id', params.worker_id)
    if (params?.service_id) search.set('service_id', params.service_id)
    if (params?.include_archived !== undefined) {
      search.set('include_archived', String(params.include_archived))
    }
    const q = search.toString()
    return request<ActivityResponse>(`/activity${q ? `?${q}` : ''}`)
  },
  getSettings: () => request<SettingsOverviewResponse>('/settings'),
}

const SGT_SHORT = new Intl.DateTimeFormat('en-GB', {
  timeZone: 'Asia/Singapore',
  day: '2-digit',
  month: 'short',
  hour: '2-digit',
  minute: '2-digit',
  hour12: false,
})

const SGT_FULL = new Intl.DateTimeFormat('en-GB', {
  timeZone: 'Asia/Singapore',
  year: 'numeric',
  month: 'short',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  second: '2-digit',
  hour12: false,
})

const SGT_TIME = new Intl.DateTimeFormat('en-GB', {
  timeZone: 'Asia/Singapore',
  hour: '2-digit',
  minute: '2-digit',
  second: '2-digit',
  hour12: false,
})

export function formatSgtShort(iso: string | null | undefined): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return '—'
  return SGT_SHORT.format(d)
}

export function formatSgtFull(iso: string | null | undefined): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return '—'
  return SGT_FULL.format(d)
}

export function formatSgtClock(ms: number): string {
  return SGT_TIME.format(new Date(ms))
}

export function formatRelativeAge(iso: string | null | undefined, nowMs: number): string {
  if (!iso) return '—'
  const ts = new Date(iso).getTime()
  if (Number.isNaN(ts)) return '—'
  const diffMin = Math.floor((nowMs - ts) / 60_000)
  if (diffMin < 1) return 'Just now'
  if (diffMin < 60) return `${diffMin}m ago`
  if (diffMin < 1440) return `${Math.floor(diffMin / 60)}h ago`
  return `${Math.floor(diffMin / 1440)}d ago`
}

export function formatBytes(bytes: number | null | undefined): string {
  if (bytes == null || !Number.isFinite(bytes)) return '—'
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KiB`
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MiB`
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GiB`
}
