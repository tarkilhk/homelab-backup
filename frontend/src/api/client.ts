export type Target = {
  id: number
  name: string
  slug: string
  plugin_name: string | null
  profile_id: string | null
  configured: boolean
  group_id: number | null
  created_at: string
  updated_at: string
}

export type Tag = {
  id: number
  slug: string
  display_name: string
  created_at: string
  updated_at: string
}

export type TagCreate = {
  name: string
}

export type TargetTagWithOrigin = {
  tag: Tag
  origin: 'AUTO' | 'DIRECT' | 'GROUP'
  source_group_id?: number | null
}

export type TagTargetAttachment = {
  target: Target
  origin: 'AUTO' | 'DIRECT' | 'GROUP'
  source_group_id?: number | null
}

export type Run = {
  id: number
  job_id: number
  started_at: string
  finished_at?: string | null
  status: 'queued' | 'running' | 'success' | 'failed' | 'partial' | 'skipped'
  operation?: 'backup' | 'restore'
  message?: string | null
  logs_text?: string | null
  display_job_name: string
  display_tag_name?: string | null
}

export type TargetRun = {
  id: number
  run_id: number
  target_id: number
  started_at: string
  finished_at?: string | null
  status: string
  operation?: 'backup' | 'restore'
  message?: string | null
  artifact_path?: string | null
  artifact_bytes?: number | null
  sha256?: string | null
  logs_text?: string | null
}

export type RunWithJob = Run & { job: Job; target_runs: TargetRun[] }

export type PluginInfo = {
  key: string
  name?: string
  description?: string
  version?: string
  restore_capability: 'automatic' | 'partial' | 'manual'
}

export type PluginProfile = {
  profile_id: string
  plugin_name: string
}

export type Job = {
  id: number
  tag_id: number
  name: string
  schedule_cron: string
  enabled: boolean
  retention_policy_json?: string | null
  created_at: string
  updated_at: string
}

export type JobListing = Job & { schedule_owner: 'web' | 'worker' | 'blocked' }

export type JobCreate = {
  tag_id: number
  name: string
  schedule_cron: string
  enabled?: boolean
  retention_policy_json?: string | null
}

export type JobUpdate = Partial<{
  tag_id: number
  name: string
  schedule_cron: string
  enabled: boolean
  retention_policy_json: string | null
}>

export type ProtectionGapReason =
  | 'not_scheduled'
  | 'never_succeeded'
  | 'scheduled_backup_missing'
  | 'evidence_unavailable'

export type TargetProtectionSummary = {
  work: boolean
  latest_export_at: string | null
  latest_export_rejected: boolean
  verified_backup_tested_at: string | null
  latest_verified_at: string | null
  last_verification_at: string | null
  latest_verified_target_run_id: number | null
  last_restore_test_at: string | null
  last_restore_target_run_id: number | null
  target_id: number
  target_name: string
  target_slug: string
  plugin_name: string | null
  covering_jobs: Array<{
    job_id: number
    name: string
    schedule_cron: string
    next_run_at: string
  }>
  latest_attempt: {
    run_id: number
    target_run_id: number
    started_at: string
    finished_at: string | null
    status: string
    message: string | null
  } | null
  latest_success: {
    run_id: number
    target_run_id: number
    finished_at: string
    artifact_path: string
    artifact_bytes: number
    sha256: string
    age_seconds: number
  } | null
  next_run_at: string | null
  consecutive_failures: number
  gap_reason: ProtectionGapReason | null
  evidence_status: string
  observed_at: string | null
  next_action: string | null
}

// Retention policy types
export type RetentionRule = {
  unit: 'day' | 'week' | 'month' | 'year'
  window: number
  keep: number
}

export type RetentionPolicy = {
  rules: RetentionRule[]
}

export type Settings = {
  id: number
  global_retention_policy_json?: string | null
  created_at: string
  updated_at: string
}

export type SettingsUpdate = {
  global_retention_policy_json?: string | null
}

export type RetentionDecision = 'keep' | 'delete' | 'failed' | 'deleted'

export type RetentionItem = {
  id: number
  target_id: number
  bytes: number
  decision: RetentionDecision
  reason: string
}

export type RetentionPreviewResult = {
  preview_id: string
  observed_at: string
  policy_revision: string
  suspension_reason: string | null
  targets_processed: number
  keep_count: number
  delete_count: number
  reconcile_count?: number
  held_bytes: number
  free_bytes: number | null
  failed_count: number
  items: RetentionItem[]
}

export type RetentionRunResult = RetentionPreviewResult

// Maintenance types
export type MaintenanceJob = {
  id: number
  key: string
  job_type: 'retention_cleanup' | string
  name: string
  schedule_cron: string
  enabled: boolean
  config_json: string | null
  visible_in_ui: boolean
  created_at: string
  updated_at: string
}

export type MaintenanceRunResult = {
  suspension_reason?: string | null
  targets_processed?: number | null
  deleted_count?: number | null
  kept_count?: number | null
  failed_count?: number | null
  error?: string | null
}

export type MaintenanceRun = {
  id: number
  maintenance_job_id: number
  started_at: string
  finished_at: string | null
  status: 'running' | 'success' | 'failed' | 'skipped'
  message: string | null
  result: MaintenanceRunResult | null
  job?: MaintenanceJob
}

// Groups API types
export type Group = {
  id: number
  name: string
  description?: string | null
  created_at: string
  updated_at: string
}

export type GroupCreate = {
  name: string
  description?: string | null
}

export type GroupUpdate = Partial<GroupCreate>

export type GroupWithTargets = Group & { targets: Target[] }
export type GroupWithTags = Group & { tags: Tag[] }

const API_BASE = '/api/v1'
// A full navigation through the authentication proxy starts a new session.
const session = new AbortController()
export const sessionSignal = session.signal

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
    signal: sessionSignal,
  })
  if (res.status === 401) {
    session.abort()
    throw Object.assign(new Error('Session expired. Sign in again.'), { status: 401 })
  }
  if (!res.ok) {
    // Proxy and validation error bodies may contain private request data.
    const message = res.status === 403
      ? 'Action denied. Check your permissions or sign in again.'
      : `Request failed (${res.status}).`
    throw Object.assign(new Error(message), { status: res.status })
  }
  if (res.status === 204) return undefined as unknown as T
  try {
    return (await res.json()) as T
  } catch {
    throw new Error('The server returned an invalid response.')
  }
}

export type TargetCreate = {
  name: string
  profile_id: string
}

export type TargetUpdate = Partial<TargetCreate>

export const api = {
  listTargets: () => request<Target[]>('/targets/'),
  getTarget: (id: number) => request<Target>(`/targets/${id}`),
  listTargetTags: (id: number) => request<TargetTagWithOrigin[]>(`/targets/${id}/tags`),
  listTargetSchedules: (id: number) => request<string[]>(`/targets/${id}/schedules`),
  createTarget: (payload: TargetCreate) =>
    request<Target>('/targets/', { method: 'POST', body: JSON.stringify(payload) }),
  updateTarget: (id: number, payload: TargetUpdate) =>
    request<Target>(`/targets/${id}`, { method: 'PUT', body: JSON.stringify(payload) }),
  deleteTarget: (id: number) => request<void>(`/targets/${id}`, { method: 'DELETE' }),
  // Connectivity tests
  testPlugin: ({ plugin_name, profile_id }: PluginProfile) =>
    request<{ ok: boolean; error?: string }>(`/plugins/${encodeURIComponent(plugin_name)}/test`, {
      method: 'POST',
      body: JSON.stringify({ profile_id }),
    }),
  testTarget: (id: number) =>
    request<{ ok: boolean; error?: string }>(`/targets/${id}/test`, { method: 'POST' }),
  listRuns: (params?: { status?: string; start_date?: string; end_date?: string; tag_id?: number }) => {
    const search = new URLSearchParams()
    if (params?.status) search.set('status', params.status)
    if (params?.start_date) search.set('start_date', params.start_date)
    if (params?.end_date) search.set('end_date', params.end_date)
    if (params?.tag_id != null) search.set('tag_id', String(params.tag_id))
    const q = search.toString()
    return request<RunWithJob[]>(`/runs/${q ? `?${q}` : ''}`)
  },
  getRun: (id: number) => request<RunWithJob>(`/runs/${id}`),
  listPlugins: () => request<PluginInfo[]>('/plugins/'),
  listProfiles: () => request<PluginProfile[]>('/plugins/profiles'),
  // Tags
  listTags: () => request<Tag[]>('/tags/'),
  getTag: (id: number) => request<Tag>(`/tags/${id}`),
  createTag: (payload: TagCreate) => request<Tag>('/tags/', { method: 'POST', body: JSON.stringify(payload) }),
  listTargetsForTag: (id: number) => request<TagTargetAttachment[]>(`/tags/${id}/targets`),
  deleteTag: (id: number) => request<void>(`/tags/${id}`, { method: 'DELETE' }),
  // Groups
  listGroups: () => request<Group[]>('/groups/'),
  createGroup: (payload: GroupCreate) => request<Group>('/groups/', { method: 'POST', body: JSON.stringify(payload) }),
  updateGroup: (id: number, payload: GroupUpdate) => request<Group>(`/groups/${id}`, { method: 'PUT', body: JSON.stringify(payload) }),
  deleteGroup: (id: number) => request<void>(`/groups/${id}`, { method: 'DELETE' }),
  getGroupTargets: (id: number) => request<GroupWithTargets>(`/groups/${id}/targets`),
  addTargetsToGroup: (id: number, target_ids: number[]) =>
    request<GroupWithTargets>(`/groups/${id}/targets`, { method: 'POST', body: JSON.stringify({ target_ids }) }),
  removeTargetsFromGroup: (id: number, target_ids: number[]) =>
    request<GroupWithTargets>(`/groups/${id}/targets`, { method: 'DELETE', body: JSON.stringify({ target_ids }) }),
  getGroupTags: (id: number) => request<GroupWithTags>(`/groups/${id}/tags`),
  addTagsToGroup: (id: number, tag_names: string[]) =>
    request<GroupWithTags>(`/groups/${id}/tags`, { method: 'POST', body: JSON.stringify({ tag_names }) }),
  removeTagsFromGroup: (id: number, tag_names: string[]) =>
    request<GroupWithTags>(`/groups/${id}/tags`, { method: 'DELETE', body: JSON.stringify({ tag_names }) }),
  // Jobs
  listJobs: () => request<JobListing[]>('/jobs/'),
  createJob: (payload: JobCreate) => request<Job>('/jobs/', { method: 'POST', body: JSON.stringify(payload) }),
  getJob: (id: number) => request<Job>(`/jobs/${id}`),
  updateJob: (id: number, payload: JobUpdate) => request<Job>(`/jobs/${id}`, { method: 'PUT', body: JSON.stringify(payload) }),
  deleteJob: (id: number) => request<void>(`/jobs/${id}`, { method: 'DELETE' }),
  runJobNow: (id: number) => request<Run>(`/jobs/${id}/run`, { method: 'POST' }),
  // Dashboard helpers
  upcomingJobs: () => request<Array<{ job_id: number; name: string; next_run_at: string }>>('/jobs/upcoming'),
  listProtection: () => request<TargetProtectionSummary[]>('/protection/targets'),
  // Available backups
  listBackupsFromDisk: () => request<Array<{
    artifact_path: string
    target_slug: string | null
    date: string | null
    plugin_name: string | null
    file_size: number
    modified_at: string
    metadata_source: 'sidecar' | 'inferred'
  }>>('/backups/from-disk'),
  // Settings
  getSettings: () => request<Settings>('/settings/'),
  updateSettings: (payload: SettingsUpdate) =>
    request<Settings>('/settings/', { method: 'PUT', body: JSON.stringify(payload) }),
  // Retention
  previewRetention: (jobId?: number, targetId?: number) => {
    const params = new URLSearchParams()
    if (jobId != null) params.set('job_id', String(jobId))
    if (targetId != null) params.set('target_id', String(targetId))
    const q = params.toString()
    return request<RetentionPreviewResult>(`/settings/retention/preview${q ? `?${q}` : ''}`, { method: 'POST' })
  },
  runRetention: (previewId: string, jobId?: number, targetId?: number) => {
    const params = new URLSearchParams()
    if (jobId != null) params.set('job_id', String(jobId))
    if (targetId != null) params.set('target_id', String(targetId))
    const q = params.toString()
    return request<RetentionRunResult>(`/settings/retention/run${q ? `?${q}` : ''}`, {
      method: 'POST',
      body: JSON.stringify({ preview_id: previewId }),
    })
  },
  // Maintenance
  listMaintenanceJobs: (visibleInUi?: boolean) => {
    const params = new URLSearchParams()
    if (visibleInUi !== undefined) params.set('visible_in_ui', String(visibleInUi))
    const q = params.toString()
    return request<MaintenanceJob[]>(`/maintenance/jobs${q ? `?${q}` : ''}`)
  },
  getMaintenanceJob: (id: number) => request<MaintenanceJob>(`/maintenance/jobs/${id}`),
  listMaintenanceRuns: (limit?: number) => {
    const params = new URLSearchParams()
    if (limit != null) params.set('limit', String(limit))
    const q = params.toString()
    return request<MaintenanceRun[]>(`/maintenance/runs${q ? `?${q}` : ''}`)
  },
  getMaintenanceRun: (id: number) => request<MaintenanceRun>(`/maintenance/runs/${id}`),
}
