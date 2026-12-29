import React from 'react'
import '@testing-library/jest-dom/vitest'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { cleanup, render, screen, within, waitFor, fireEvent } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createMemoryRouter, RouterProvider } from 'react-router-dom'
import DashboardPage from '../Dashboard'

// Simplify framer-motion in tests and strip animation props
vi.mock('framer-motion', () => {
  type MotionTestProps = React.PropsWithChildren<Record<string, unknown>>
  const passthrough = (Tag: keyof React.JSX.IntrinsicElements) => ({ children, ...rest }: MotionTestProps) => {
    // Remove animation-related props to avoid DOM warnings
    // eslint-disable-next-line @typescript-eslint/no-unused-vars
    const { initial, animate, transition, whileHover, whileTap, whileFocus, exit, ...others } = rest || {}
    return React.createElement(Tag, others, children)
  }
  return { motion: { div: passthrough('div'), section: passthrough('section') } }
})

// Mock API client used by the page
vi.mock('../../api/client', () => {
  return {
    api: {
      listTargets: vi.fn(),
      listJobs: vi.fn(),
      listPlugins: vi.fn(),
      listRuns: vi.fn(),
      upcomingJobs: vi.fn(),
      listProtection: vi.fn(),
    },
  }
})

// Import the mocked api to configure behaviors per test
import { api, type TargetProtectionSummary } from '../../api/client'

function renderWithClient(ui: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const router = createMemoryRouter([
    { path: '/', element: ui },
    { path: '/targets', element: <div>Targets</div> },
    { path: '/jobs', element: <div>Jobs</div> },
    { path: '/runs', element: <div>Runs</div> },
  ], { initialEntries: ['/'] })
  return render(
    <QueryClientProvider client={client}>
      <RouterProvider router={router} />
    </QueryClientProvider>
  )
}

describe('DashboardPage', () => {
  afterEach(cleanup)

  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(api.listTargets).mockResolvedValue([])
    vi.mocked(api.listJobs).mockResolvedValue([])
    vi.mocked(api.listPlugins).mockResolvedValue([])
    vi.mocked(api.listRuns).mockResolvedValue([])
    vi.mocked(api.upcomingJobs).mockResolvedValue([])
    vi.mocked(api.listProtection).mockResolvedValue([])
  })

  it('shows KPI numbers based on API responses and computes success rate', async () => {
    // Arrange API mocks
    vi.mocked(api.listTargets).mockResolvedValue([{ id: 1, name: 'T1', slug: 't1', created_at: '', updated_at: '' }])
    vi.mocked(api.listJobs).mockResolvedValue([
      { id: 10, tag_id: 101, name: 'Job A', schedule_cron: '* * * * *', enabled: true, created_at: '', updated_at: '' },
    ])
    vi.mocked(api.listPlugins).mockResolvedValue([
      { key: 'local-files', name: 'Local Files', version: '1.0.0' },
      { key: 's3', name: 'Amazon S3', version: '1.0.0' },
      { key: 'gdrive', name: 'Google Drive', version: '1.0.0' },
    ])
    vi.mocked(api.listRuns).mockImplementation((params) => {
      if (params && params.start_date) {
        // Last 24h stats: 2 runs, 1 success
        return Promise.resolve([
          { id: 1, job_id: 10, status: 'success', started_at: new Date().toISOString(), finished_at: new Date().toISOString(), job: { id: 10, tag_id: 101, name: 'Job A', schedule_cron: '* * * * *', enabled: true, created_at: '', updated_at: '' } },
          { id: 2, job_id: 10, status: 'failed', started_at: new Date().toISOString(), finished_at: new Date().toISOString(), job: { id: 10, tag_id: 101, name: 'Job A', schedule_cron: '* * * * *', enabled: true, created_at: '', updated_at: '' } },
        ])
      }
      // Recent runs list (3 items)
      return Promise.resolve([
        { id: 3, job_id: 10, status: 'success', started_at: new Date().toISOString(), finished_at: new Date().toISOString(), job: { id: 10, tag_id: 101, name: 'Job A', schedule_cron: '* * * * *', enabled: true, created_at: '', updated_at: '' } },
        { id: 4, job_id: 10, status: 'failed', started_at: new Date().toISOString(), finished_at: new Date().toISOString(), job: { id: 10, tag_id: 101, name: 'Job B', schedule_cron: '* * * * *', enabled: true, created_at: '', updated_at: '' } },
        { id: 5, job_id: 10, status: 'running', started_at: new Date().toISOString(), finished_at: null, job: { id: 10, tag_id: 101, name: 'Job C', schedule_cron: '* * * * *', enabled: true, created_at: '', updated_at: '' } },
      ])
    })
    vi.mocked(api.upcomingJobs).mockResolvedValue([
      { job_id: 10, name: 'Backup Daily', next_run_at: new Date(Date.now() + 60_000).toISOString() },
      { job_id: 11, name: 'Backup Weekly', next_run_at: new Date(Date.now() + 120_000).toISOString() },
    ])

    renderWithClient(<DashboardPage />)

    // Targets card shows "1"
    const targetsLabel = await screen.findByText('Targets')
    const targetsCard = targetsLabel.parentElement!.parentElement as HTMLElement
    expect(within(targetsCard).getByText('1')).toBeInTheDocument()

    // Jobs card shows "1"
    const jobsLabel = screen.getByText('Jobs')
    const jobsCard = jobsLabel.parentElement!.parentElement as HTMLElement
    expect(within(jobsCard).getByText('1')).toBeInTheDocument()

    // Plugins card shows "3"
    const pluginsLabel = screen.getByText('Plugins')
    const pluginsCard = pluginsLabel.parentElement!.parentElement as HTMLElement
    expect(within(pluginsCard).getByText('3')).toBeInTheDocument()

    // Runs (24h) shows "2"
    const runsLabel = screen.getByText('Runs (24h)')
    const runsCard = runsLabel.parentElement!.parentElement as HTMLElement
    expect(within(runsCard).getByText('2')).toBeInTheDocument()

    // Success rate shows 50%
    await screen.findByText('Run success (24h)')
    expect(screen.getByText('50%')).toBeInTheDocument()

    // Recent Runs list shows job names
    await waitFor(() => {
      expect(screen.getByText('Job A')).toBeInTheDocument()
      expect(screen.getByText('Job B')).toBeInTheDocument()
    })

    // Upcoming Jobs list shows items
    await waitFor(() => {
      expect(screen.getByText('Backup Daily')).toBeInTheDocument()
      expect(screen.getByText('Backup Weekly')).toBeInTheDocument()
    })

    // Ensure listRuns was invoked both for 24h window and recent list
    expect(vi.mocked(api.listRuns).mock.calls.length).toBeGreaterThanOrEqual(2)
    const firstCallArg = vi.mocked(api.listRuns).mock.calls.find(([params]) => params?.start_date)
    expect(firstCallArg).toBeTruthy()
  })

  it('shows protection facts and exact gap reasons for every target', async () => {
    vi.mocked(api.listTargets).mockResolvedValue([])
    vi.mocked(api.listJobs).mockResolvedValue([])
    vi.mocked(api.listPlugins).mockResolvedValue([])
    vi.mocked(api.listRuns).mockResolvedValue([])
    vi.mocked(api.upcomingJobs).mockResolvedValue([])
    vi.mocked(api.listProtection).mockResolvedValue([
      {
        target_id: 1,
        target_name: 'PostgreSQL',
        target_slug: 'postgresql',
        plugin_name: 'postgresql',
        covering_jobs: [{ job_id: 10, name: 'Nightly databases', schedule_cron: '0 2 * * *', next_run_at: '2026-08-15T02:00:00Z' }],
        latest_attempt: { run_id: 20, target_run_id: 30, started_at: '2026-08-14T01:00:00Z', finished_at: '2026-08-14T01:01:00Z', status: 'failed', message: 'connection refused' },
        latest_success: { run_id: 19, target_run_id: 29, finished_at: '2026-08-13T01:01:00Z', artifact_path: '/backups/postgresql/dump.sql', artifact_bytes: 128, sha256: 'a'.repeat(64), age_seconds: 90000 },
        next_run_at: '2026-08-15T02:00:00Z',
        consecutive_failures: 2,
        gap_reason: 'scheduled_backup_missing',
        evidence_status: 'ok', observed_at: '2026-08-14T04:00:00Z', next_action: null,
      },
      {
        target_id: 2,
        target_name: 'Pi-hole',
        target_slug: 'pi-hole',
        plugin_name: 'pihole',
        covering_jobs: [],
        latest_attempt: null,
        latest_success: null,
        next_run_at: null,
        consecutive_failures: 0,
        gap_reason: 'not_scheduled',
        evidence_status: 'ok', observed_at: '2026-08-14T04:00:00Z', next_action: null,
      },
      {
        target_id: 3,
        target_name: 'Vaultwarden',
        target_slug: 'vaultwarden',
        plugin_name: 'vaultwarden',
        covering_jobs: [{ job_id: 11, name: 'Nightly apps', schedule_cron: '0 3 * * *', next_run_at: '2026-08-15T03:00:00Z' }],
        latest_attempt: null,
        latest_success: null,
        next_run_at: '2026-08-15T03:00:00Z',
        consecutive_failures: 0,
        gap_reason: 'never_succeeded',
        evidence_status: 'ok', observed_at: '2026-08-14T04:00:00Z', next_action: null,
      },
    ])

    renderWithClient(<DashboardPage />)

    expect(await screen.findByRole('heading', { name: 'Backup protection' })).toBeInTheDocument()
    const postgresqlRow = screen.getByText('PostgreSQL').closest('tr') as HTMLElement
    expect(within(postgresqlRow).getByText('Backup overdue')).toBeInTheDocument()
    expect(
      within(postgresqlRow).getByText('2 consecutive attempts failed since the last valid backup.')
    ).toBeInTheDocument()
    expect(within(postgresqlRow).getByText('2')).toBeInTheDocument()
    expect(within(postgresqlRow).getByText('Nightly databases')).toBeInTheDocument()
    expect(within(postgresqlRow).getByRole('link', { name: 'Review last run' })).toHaveAttribute('href', '/runs')
    expect(screen.getByText('Not scheduled')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Set up a schedule' })).toHaveAttribute('href', '/targets/2/jobs')
    expect(screen.getByText('No verified backup')).toBeInTheDocument()
  })

  it('does not present an API failure as an empty target list', async () => {
    vi.mocked(api.listTargets).mockResolvedValue([])
    vi.mocked(api.listJobs).mockResolvedValue([])
    vi.mocked(api.listPlugins).mockResolvedValue([])
    vi.mocked(api.listRuns).mockResolvedValue([])
    vi.mocked(api.upcomingJobs).mockResolvedValue([])
    vi.mocked(api.listProtection).mockRejectedValueOnce(new Error('unavailable'))

    renderWithClient(<DashboardPage />)

    expect(await screen.findByText('Protection facts could not be loaded.')).toBeInTheDocument()
    expect(screen.queryByText('No targets configured.')).not.toBeInTheDocument()
    const warning = screen.getByRole('alert')
    expect(warning).toHaveTextContent(/check.*api/i)
    fireEvent.click(within(warning).getByRole('button', { name: 'Retry' }))
    expect(await screen.findByText('No targets configured.')).toBeInTheDocument()
  })

  it('distinguishes unavailable history and schedule evidence from empty lists', async () => {
    vi.mocked(api.listRuns).mockRejectedValue(new Error('unavailable'))
    vi.mocked(api.upcomingJobs).mockRejectedValue(new Error('unavailable'))

    renderWithClient(<DashboardPage />)

    expect(await screen.findByText(/run history unavailable/i)).toBeInTheDocument()
    expect(await screen.findByText(/upcoming schedule unavailable/i)).toBeInTheDocument()
    expect(screen.queryByText(/no recent runs|no jobs scheduled/i)).not.toBeInTheDocument()
  })

  it('warns about targets omitted from the protection response', async () => {
    vi.mocked(api.listTargets).mockResolvedValue([{
      id: 42, name: 'Work invoices', slug: 'work-invoices', plugin_name: 'invoiceninja',
      configured: true, profile_id: 'billing', group_id: null, created_at: '', updated_at: '',
    }])

    renderWithClient(<DashboardPage />)

    const warning = await screen.findByRole('alert')
    expect(warning).toHaveTextContent(/missing.*work invoices/i)
    expect(screen.queryByText('No targets configured.')).not.toBeInTheDocument()
  })

  it('warns when the reported next run has already passed and offers a fresh check', async () => {
    const stale: TargetProtectionSummary = {
      latest_export_rejected: false, verified_backup_tested_at: null,
      work: true, latest_verified_target_run_id: 29, last_verification_at: '2000-01-01T03:01:30Z',
      latest_export_at: '2000-01-01T03:01:00Z', latest_verified_at: '2000-01-01T03:01:00Z', last_restore_test_at: null, last_restore_target_run_id: null,
      target_id: 4, target_name: 'Billing', target_slug: 'billing', plugin_name: 'invoiceninja',
      covering_jobs: [{ job_id: 11, name: 'Nightly apps', schedule_cron: '0 3 * * *', next_run_at: '2000-01-02T03:00:00Z' }],
      latest_attempt: { run_id: 19, target_run_id: 29, status: 'success', started_at: '2000-01-01T03:00:00Z', finished_at: '2000-01-01T03:01:00Z', message: null },
      latest_success: { run_id: 19, target_run_id: 29, finished_at: '2000-01-01T03:01:00Z', artifact_path: '/redacted', artifact_bytes: 128, sha256: 'a'.repeat(64), age_seconds: 30 },
      next_run_at: '2000-01-02T03:00:00Z', consecutive_failures: 0, gap_reason: null,
      evidence_status: 'ok', observed_at: '2000-01-01T03:01:30Z', next_action: null,
    }
    vi.mocked(api.listProtection).mockResolvedValueOnce([stale]).mockResolvedValue([{
      ...stale, gap_reason: 'scheduled_backup_missing',
    }])
    renderWithClient(<DashboardPage />)

    const row = await screen.findByRole('row', { name: /Billing/ })
    expect(row).toHaveTextContent('Schedule information is stale')
    expect(row).not.toHaveTextContent(/no gap|30s old|backup recorded/i)
    fireEvent.click(within(row).getByRole('button', { name: 'Refresh protection' }))
    expect(await screen.findByText('Backup overdue')).toBeInTheDocument()
  })

  it.each([
    ['stale', 'Repository scan is stale'],
    ['absent', 'Repository missing'],
    ['wrong', 'Wrong repository'],
    ['full', 'Repository full'],
    ['read_only', 'Read-only repository'],
    ['unreadable', 'Repository unreadable'],
    ['timeout', 'Repository scan timed out'],
    ['error', 'Repository scan failed'],
    ['unrecognized_status', 'Evidence unavailable'],
  ])('shows %s storage evidence and the server action without claiming a fresh backup', async (status, label) => {
    const observed = '2026-08-13T04:00:00Z'
    vi.mocked(api.listProtection).mockResolvedValue([{
      target_id: 4, target_name: 'Billing', target_slug: 'billing', plugin_name: 'invoiceninja',
      covering_jobs: [{ job_id: 11, name: 'Nightly apps', schedule_cron: '0 3 * * *', next_run_at: '2099-01-02T03:00:00Z' }],
      latest_attempt: { run_id: 19, target_run_id: 29, status: 'success', started_at: '2026-08-13T03:00:00Z', finished_at: '2026-08-13T03:01:00Z', message: null },
      latest_success: null, next_run_at: '2099-01-02T03:00:00Z', consecutive_failures: 0,
      gap_reason: 'evidence_unavailable', evidence_status: status, observed_at: observed,
      next_action: 'Review the storage observer on the backup host.',
    }])
    renderWithClient(<DashboardPage />)
    const row = await screen.findByRole('row', { name: /Billing/ })
    expect(row).toHaveTextContent(label)
    expect(row).toHaveTextContent('Review the storage observer on the backup host.')
    expect(row.querySelector('time')).toHaveAttribute('datetime', observed)
    expect(row).not.toHaveTextContent(/backup recorded|unrecognized_status/i)
  })

  it('distinguishes a successful run from a readable backup when storage is full', async () => {
    vi.mocked(api.listProtection).mockResolvedValue([{
      target_id: 4, target_name: 'Billing', target_slug: 'billing', plugin_name: 'invoiceninja',
      covering_jobs: [{ job_id: 11, name: 'Nightly apps', schedule_cron: '0 3 * * *', next_run_at: '2099-01-02T03:00:00Z' }],
      latest_attempt: { run_id: 19, target_run_id: 29, status: 'success', started_at: '2026-08-13T03:00:00Z', finished_at: '2026-08-13T03:01:00Z', message: null },
      latest_success: null, next_run_at: '2099-01-02T03:00:00Z', consecutive_failures: 0,
      gap_reason: 'never_succeeded', evidence_status: 'full', observed_at: '2026-08-13T04:00:00Z',
      next_action: 'Free space on /backups before the next backup run.',
    }])
    renderWithClient(<DashboardPage />)
    const row = await screen.findByRole('row', { name: /Billing/ })
    expect(row).toHaveTextContent('No verified backup')
    expect(row).toHaveTextContent('Repository full')
    expect(row).toHaveTextContent('Free space on /backups before the next backup run.')
    expect(row).not.toHaveTextContent(/never succeeded|run its first backup/i)
  })

  it('keeps missing schedules visible while waiting for the first observation', async () => {
    vi.mocked(api.listProtection).mockResolvedValue([{
      target_id: 1, target_name: 'Billing', target_slug: 'billing', plugin_name: 'invoiceninja',
      covering_jobs: [], latest_attempt: null, latest_success: null, next_run_at: null, consecutive_failures: 0,
      gap_reason: 'not_scheduled', evidence_status: 'never_observed', observed_at: null,
      next_action: 'Wait for the background storage observer to complete its first scan.',
    }])
    renderWithClient(<DashboardPage />)
    const row = await screen.findByRole('row', { name: /Billing/ })
    expect(row).toHaveTextContent('Not scheduled')
    expect(row).toHaveTextContent('No repository scan yet')
    expect(row).toHaveTextContent('Wait for the background storage observer to complete its first scan.')
    expect(row.querySelector('time')).toBeNull()
  })

  it.each([
    ['ok', '2026-08-13T04:00:00Z', 'Backup recorded'],
    ['ok', null, 'Evidence unavailable'],
    ['stale', '2026-08-13T04:00:00Z', 'Repository scan is stale'],
  ])('requires a successful scan with a timestamp to show a recorded backup (%s, %s)', async (status, observed, label) => {
    vi.mocked(api.listProtection).mockResolvedValue([{
      target_id: 4, target_name: 'Billing', target_slug: 'billing', plugin_name: 'invoiceninja',
      covering_jobs: [{ job_id: 11, name: 'Nightly apps', schedule_cron: '0 3 * * *', next_run_at: '2099-01-02T03:00:00Z' }],
      latest_attempt: { run_id: 19, target_run_id: 29, status: 'success', started_at: '2026-08-13T03:00:00Z', finished_at: '2026-08-13T03:01:00Z', message: null },
      latest_success: { run_id: 19, target_run_id: 29, finished_at: '2026-08-13T03:01:00Z', artifact_path: '/redacted', artifact_bytes: 128, sha256: 'a'.repeat(64), age_seconds: 3540 },
      work: true, latest_verified_target_run_id: 29, last_verification_at: observed, latest_export_at: '2026-08-13T03:01:00Z',
      latest_verified_at: '2026-08-13T03:01:00Z', last_restore_test_at: null, last_restore_target_run_id: null,
      next_run_at: '2099-01-02T03:00:00Z', consecutive_failures: 0,
      gap_reason: null, evidence_status: status, observed_at: observed, next_action: null,
    }])
    renderWithClient(<DashboardPage />)
    const row = await screen.findByRole('row', { name: /Billing/ })
    expect(row).toHaveTextContent(label)
    if (label !== 'Backup recorded') expect(row).not.toHaveTextContent('Backup recorded')
    else expect(row.querySelector('time')).toHaveAttribute('datetime', observed)
  })

  it.each([null, 'unknown_reason'])('does not infer protection from missing evidence or an unknown reason (%s)', async (gap) => {
    vi.mocked(api.listProtection).mockResolvedValue([{
      target_id: 3, target_name: 'Vaultwarden', target_slug: 'vaultwarden', plugin_name: 'vaultwarden',
      covering_jobs: [{ job_id: 11, name: 'Nightly apps', schedule_cron: '0 3 * * *', next_run_at: '2027-08-15T03:00:00Z' }],
      latest_attempt: null,
      latest_success: gap ? { run_id: 19, target_run_id: 29, finished_at: '2026-08-13T01:01:00Z', artifact_path: '/redacted', artifact_bytes: 128, sha256: 'a'.repeat(64), age_seconds: 30 } : null,
      evidence_status: 'ok', observed_at: '2026-08-14T04:00:00Z', next_action: null,
      next_run_at: '2027-08-15T03:00:00Z', consecutive_failures: 0, gap_reason: gap as TargetProtectionSummary['gap_reason'],
    }])

    renderWithClient(<DashboardPage />)

    const row = await screen.findByRole('row', { name: /Vaultwarden/ })
    expect(row).toHaveTextContent('Evidence unavailable')
    expect(row).toHaveTextContent(/check.*repository/i)
    expect(row).not.toHaveTextContent(/no gap|30s old|unknown_reason/i)
  })
})

describe('Recovery evidence', () => {
  afterEach(cleanup)
  const ago = (minutes: number) => new Date(Date.now() - minutes * 60000).toISOString()
  const target: TargetProtectionSummary = {
    target_id: 1, target_name: 'Invoice Ninja', target_slug: 'billing', work: true,
    latest_export_rejected: false, verified_backup_tested_at: null,
    plugin_name: 'invoiceninja_composite', latest_success: null,
    latest_attempt: { status: 'failed', message: 'Billing capture failed', started_at: ago(5), finished_at: ago(3), target_run_id: 8, run_id: 10 },
    covering_jobs: [{ job_id: 1, name: 'Hourly', schedule_cron: '0 * * * *', next_run_at: ago(-10) }],
    next_run_at: ago(-10), consecutive_failures: 1, gap_reason: 'evidence_unavailable',
    evidence_status: 'receipt_only', observed_at: null, next_action: null,
    latest_export_at: ago(15), latest_verified_at: ago(120), last_verification_at: ago(20),
    latest_verified_target_run_id: 6, last_restore_test_at: ago(10), last_restore_target_run_id: 4,
  }
  it('puts work first and keeps the failed attempt and the older restore separate from the verified cut', async () => {
    vi.mocked(api.listProtection).mockResolvedValue([
      { ...target, target_id: 2, work: false, target_name: 'Audio library' }, target,
    ])
    renderWithClient(<DashboardPage />)
    const row = await screen.findByRole('row', { name: /Invoice Ninja/ })
    expect(screen.getAllByRole('row')[1]).toBe(row)
    expect(within(row).getByText('Billing capture failed')).toBeVisible()
    expect(within(row).getByText('2h ago')).toBeVisible()
    expect(within(row).getByText('15m ago')).toBeVisible()
    expect(within(row).getByText('Earlier backup')).toBeVisible()
    expect(within(row).getByText(/worker readback/i)).toBeVisible()
    expect(within(row).getByRole('link', { name: 'Review last run' })).toBeVisible()
    fireEvent.click(screen.getByRole('button', { name: /^Work / }))
    expect(screen.queryByText('Audio library')).toBeNull()
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'unmatched' } })
    expect(screen.getByText('No matching services.')).toBeVisible()
  })
  it('flags a rejected export and keeps proof for the newest verified backup even if an older one was tested later', async () => {
    vi.mocked(api.listProtection).mockResolvedValue([{
      ...target, plugin_name: 'invoiceninja', latest_attempt: null,
      evidence_status: 'ok', gap_reason: null, observed_at: target.last_verification_at, last_verification_at: target.last_verification_at,
      latest_success: { run_id: 4, target_run_id: 6, finished_at: target.latest_verified_at!,
        artifact_path: '/redacted', artifact_bytes: 128, sha256: 'a'.repeat(64), age_seconds: 7200 },
      latest_export_at: ago(30), latest_export_rejected: true, verified_backup_tested_at: ago(35),
    }])
    renderWithClient(<DashboardPage />)
    const row = await screen.findByRole('row', { name: /Invoice Ninja/ })
    expect(row).toHaveTextContent('Latest export failed verification')
    expect(row).toHaveTextContent('Latest verified backup tested')
    expect(row).not.toHaveTextContent('Awaiting verification')
    expect(screen.getByRole('button', { name: 'Untested 0' })).toBeVisible()
  })
  it('never claims a future test or a missing readback as evidence', async () => {
    vi.mocked(api.listProtection).mockResolvedValue([{
      ...target, last_restore_test_at: ago(-5), last_restore_target_run_id: 6, last_verification_at: null,
    }])
    renderWithClient(<DashboardPage />)
    const row = await screen.findByRole('row', { name: /Invoice Ninja/ })
    expect(row).not.toHaveTextContent(/2h ago|latest backup tested/i)
    expect(row).toHaveTextContent(/unavailable/i)
  })
})
