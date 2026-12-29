import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { MaintenanceRun } from '../../api/client'
import MaintenanceJobsPage from '../MaintenanceJobs'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

function showRun(status: MaintenanceRun['status'], result: MaintenanceRun['result']) {
  const run: MaintenanceRun = {
    id: 7, maintenance_job_id: 3, status, result, message: 'private diagnostic',
    started_at: '2026-11-13T03:00:00Z', finished_at: '2026-11-13T03:00:20Z',
  }
  vi.stubGlobal('fetch', vi.fn(async () => Response.json([run])))
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MaintenanceJobsPage />
    </QueryClientProvider>,
  )
}

it('keeps all cleanup counts visible alongside a safe failure summary', async () => {
  showRun('failed', {
    targets_processed: 5, deleted_count: 1, kept_count: 7, failed_count: 2,
    error: 'private diagnostic',
  })
  const row = await screen.findByRole('row', { name: /Failed/ })
  expect(row).toHaveTextContent(/Targets: 5/)
  expect(row).toHaveTextContent(/Deleted: 1/)
  expect(row).toHaveTextContent(/Kept: 7/)
  expect(row).toHaveTextContent(/Failures: 2/)
  expect(row).toHaveTextContent('Maintenance failed')
  expect(row).not.toHaveTextContent('private diagnostic')
})

it('explains suspended cleanup and displays zero counts for a skipped run', async () => {
  showRun('skipped', {
    targets_processed: 2, deleted_count: 0, kept_count: 5, failed_count: 0,
    suspension_reason: 'Cleanup suspended. Check storage mount and repository identity.',
    error: null,
  })
  const row = await screen.findByRole('row', { name: /Skipped/ })
  expect(row).toHaveTextContent('Cleanup suspended. Check storage mount and repository identity.')
  expect(row).toHaveTextContent(/Deleted: 0/)
  expect(row).toHaveTextContent(/Failures: 0/)
  expect(row).not.toHaveTextContent(/private diagnostic|maintenance failed/i)
})
