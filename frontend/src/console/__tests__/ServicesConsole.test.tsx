import { afterEach, describe, expect, it, vi, beforeEach } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createMemoryRouter, matchRoutes, RouterProvider } from 'react-router-dom'
import { getConsoleRoutes } from '../ConsoleApp'
import { consoleApi, type ServiceDetailResponse, type ServicesOverviewResponse } from '../api'

const SERVICE_ID = '00000000-0000-4000-8000-000000000012'

const sampleOverview: ServicesOverviewResponse = {
  server_time: '2026-06-01T02:00:00Z',
  display_timezone: 'Asia/Singapore',
  services: [
    {
      service_id: SERVICE_ID,
      source_id: '00000000-0000-0000-0000-00000000000c',
      name: 'Invoice Ninja',
      tier: 'work',
      worker_id: 'docker',
      worker_name: 'Docker VM',
      worker_status: 'online',
      worker_last_seen_at: '2026-06-01T01:59:55Z',
      profile_id: 'invoiceninja_billing',
      plugin_name: 'invoiceninja_composite',
      profile_missing: false,
      scope_summary: 'Invoices, clients, documents and application files.',
      exclusions_summary: 'Temporary caches and logs.',
      recovery_note: 'Recovery also needs the original application key.',
      schedule_cron: '0 2 * * *',
      enabled: true,
      sync_pending: false,
      next_runs: ['2026-06-01T18:00:00Z', '2026-06-02T18:00:00Z', '2026-06-03T18:00:00Z'],
      labels: ['Finance'],
      status_code: 'healthy',
      status_label: 'Protected',
      status_detail: 'Verified by worker readback. Run an isolated restore drill to confirm recovery.',
      overdue_minutes: null,
      latest_attempt: null,
      last_verified_attempt: {
        attempt_id: 'att-2',
        service_id: SERVICE_ID,
        worker_id: 'docker',
        kind: 'backup',
        trigger: 'scheduled',
        status: 'verified',
        requested_at: '2026-06-01T01:00:00Z',
        expires_at: null,
        started_at: '2026-06-01T01:00:01Z',
        cut_time: '2026-06-01T01:00:05Z',
        finished_at: '2026-06-01T01:00:12Z',
        verified_at: '2026-06-01T01:00:12Z',
        source_version: 'billing-v1:da464a12c1f4',
        repository_id: 'a'.repeat(64),
        snapshot_id: 'b'.repeat(64),
        manifest_digest: 'c'.repeat(64),
        capture_id: 'cap-2',
        bytes_total: 4096,
        restore_tested_at: null,
        restore_drill_id: null,
        error_code: null,
        message: 'Verified by worker readback.',
      },
      last_restore_tested_attempt: {
        attempt_id: 'att-1',
        service_id: SERVICE_ID,
        worker_id: 'docker',
        kind: 'backup',
        trigger: 'manual',
        status: 'verified',
        requested_at: '2026-05-31T01:00:00Z',
        expires_at: null,
        started_at: '2026-05-31T01:00:01Z',
        cut_time: '2026-05-31T01:00:05Z',
        finished_at: '2026-05-31T01:00:12Z',
        verified_at: '2026-05-31T01:00:12Z',
        source_version: 'billing-v1:da464a12c1f4',
        repository_id: 'a'.repeat(64),
        snapshot_id: 'd'.repeat(64),
        manifest_digest: 'e'.repeat(64),
        capture_id: 'cap-1',
        bytes_total: 4000,
        restore_tested_at: '2026-05-31T08:00:00Z',
        restore_drill_id: 'drill-1',
        error_code: null,
        message: 'Verified by worker readback.',
      },
      latest_verified_is_restore_tested: false,
      retention_note: 'Retention managed by homelab-infra',
      retention_policy_url: null,
      monitoring_url: null,
    },
  ],
  unscheduled_profiles: [],
  missing_workers: [
    {
      worker_id: 'nas',
      display_name: 'TarkilNAS',
      expected: true,
      status: 'never_reported',
      last_seen_at: null,
      applied_revision: 0,
      catalog_mismatch: false,
    },
  ],
  workers: [
    {
      worker_id: 'docker',
      display_name: 'Docker VM',
      expected: true,
      status: 'online',
      last_seen_at: '2026-06-01T01:59:55Z',
      applied_revision: 1,
      catalog_mismatch: false,
    },
    {
      worker_id: 'nas',
      display_name: 'TarkilNAS',
      expected: true,
      status: 'never_reported',
      last_seen_at: null,
      applied_revision: 0,
      catalog_mismatch: false,
    },
  ],
}

const sampleDetail: ServiceDetailResponse = {
  server_time: sampleOverview.server_time,
  display_timezone: 'Asia/Singapore',
  service: sampleOverview.services[0],
  recovery_points: [
    sampleOverview.services[0].last_verified_attempt!,
    sampleOverview.services[0].last_restore_tested_attempt!,
  ],
  attempts: [
    sampleOverview.services[0].last_verified_attempt!,
    sampleOverview.services[0].last_restore_tested_attempt!,
  ],
}

function renderConsole(initialEntry = '/') {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  })
  const router = createMemoryRouter(getConsoleRoutes(), { initialEntries: [initialEntry] })
  return render(
    <QueryClientProvider client={client}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  )
}

describe('Service-first console (Milestone 1)', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
  })

  afterEach(() => {
    cleanup()
  })

  it('routes /restore to the catch-all page and exposes no restore API method', () => {
    expect(matchRoutes(getConsoleRoutes(), '/restore')?.at(-1)?.route.path).toBe('*')
    expect(consoleApi).not.toHaveProperty('restore')
  })

  it('shows Services home with work service, earlier restore proof, and missing host alert', async () => {
    vi.spyOn(consoleApi, 'getSession').mockResolvedValue({ actor: 'alice', role: 'operator' })
    vi.spyOn(consoleApi, 'listServices').mockResolvedValue(sampleOverview)

    renderConsole('/')

    expect(await screen.findByRole('heading', { name: 'Services' })).toBeInTheDocument()
    expect(await screen.findByRole('link', { name: 'Invoice Ninja' })).toBeInTheDocument()
    expect(screen.getByText(/Expected host has never reported/)).toBeInTheDocument()
    expect(screen.getByText(/Earlier copy/)).toBeInTheDocument()
    expect(screen.queryByText(/Plugins/)).not.toBeInTheDocument()
    expect(screen.queryByText(/Run success/)).not.toBeInTheDocument()
  })

  it('hides write controls for viewer role on Service detail', async () => {
    vi.spyOn(consoleApi, 'getSession').mockResolvedValue({ actor: 'bob', role: 'viewer' })
    vi.spyOn(consoleApi, 'listServices').mockResolvedValue(sampleOverview)
    vi.spyOn(consoleApi, 'getServiceDetail').mockResolvedValue(sampleDetail)

    renderConsole(`/services/${SERVICE_ID}`)

    expect(await screen.findByRole('heading', { name: 'Invoice Ninja' })).toBeInTheDocument()
    expect(screen.getByText('Read-only viewer')).toBeInTheDocument()
    expect(screen.getByText('Retention managed by homelab-infra')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Back up now' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Test connection' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Edit schedule' })).not.toBeInTheDocument()
  })

  it('allows an operator to edit schedule and labels inline on Service detail', async () => {
    vi.spyOn(consoleApi, 'getSession').mockResolvedValue({ actor: 'alice', role: 'operator' })
    vi.spyOn(consoleApi, 'listServices').mockResolvedValue(sampleOverview)
    vi.spyOn(consoleApi, 'getServiceDetail').mockResolvedValue(sampleDetail)
    const updateSpy = vi
      .spyOn(consoleApi, 'updateService')
      .mockResolvedValue({ ...sampleOverview.services[0], schedule_cron: '30 4 * * *', sync_pending: true })

    renderConsole(`/services/${SERVICE_ID}`)

    fireEvent.click(await screen.findByRole('button', { name: 'Edit schedule' }))
    const cronInput = screen.getByLabelText(/Cron schedule/)
    fireEvent.change(cronInput, { target: { value: '30 4 * * *' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))

    await waitFor(() => {
      expect(updateSpy).toHaveBeenCalledWith(SERVICE_ID, {
        schedule_cron: '30 4 * * *',
        enabled: true,
        labels: ['Finance'],
      })
    })
  })

  it('renders Activity with archived service history and Settings with worker health and external retention', async () => {
    vi.spyOn(consoleApi, 'getSession').mockResolvedValue({ actor: 'alice', role: 'operator' })
    vi.spyOn(consoleApi, 'listServices').mockResolvedValue(sampleOverview)
    vi.spyOn(consoleApi, 'listActivity').mockResolvedValue({
      server_time: '2026-06-01T02:00:00Z',
      display_timezone: 'Asia/Singapore',
      items: [
        {
          ...sampleOverview.services[0].last_verified_attempt!,
          service_name: 'Legacy Vaultwarden 1.37.1',
          worker_name: 'TarkilNAS',
          service_archived: true,
        },
      ],
    })
    vi.spyOn(consoleApi, 'getSettings').mockResolvedValue({
      server_time: '2026-06-01T02:00:00Z',
      display_timezone: 'Asia/Singapore',
      retention_note: 'Retention managed by homelab-infra',
      retention_policy_url: 'https://gitea.example.test/retention',
      monitoring_url: 'https://grafana.example.test/d/backups',
      email_notifications_configured: true,
      archived_services_count: 1,
      workers: sampleOverview.workers,
    })

    renderConsole('/activity')
    expect(await screen.findByRole('heading', { name: 'Activity' })).toBeInTheDocument()
    expect(await screen.findByText('Legacy Vaultwarden 1.37.1')).toBeInTheDocument()
    expect(screen.getByText('Archived')).toBeInTheDocument()

    cleanup()
    renderConsole('/settings')
    expect(await screen.findByRole('heading', { name: 'Settings' })).toBeInTheDocument()
    expect(await screen.findByText('Retention managed by homelab-infra')).toBeInTheDocument()
    expect(screen.getByText('Failure email configured')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /Retention policy/ })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /NAS & storage monitoring/ })).toBeInTheDocument()
  })
})
