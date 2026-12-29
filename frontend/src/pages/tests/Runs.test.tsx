import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, cleanup, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import RunsPage from '../Runs'
import React, { type ReactNode } from 'react'
import { MemoryRouter } from 'react-router-dom'

let nowIso = new Date().toISOString()

vi.stubGlobal('fetch', vi.fn(async (url: string) => {
  // List runs (with optional query)
  if (url.endsWith('/runs/') || String(url).includes('/runs/?')) {
    return new Response(JSON.stringify([
      { id: 1, job_id: 1, status: 'success', operation: 'backup', started_at: nowIso, finished_at: nowIso, display_job_name: 'Daily pihole backup', display_tag_name: 'Pihole', job: { id: 1, tag_id: 1, name: 'Daily pihole backup', schedule_cron: '* * * * *', enabled: true, created_at: nowIso, updated_at: nowIso }, target_runs: [] },
      { id: 2, job_id: 2, status: 'success', operation: 'restore', started_at: nowIso, finished_at: nowIso, display_job_name: 'Secondary Pihole Restore', message: 'Historical import result', display_tag_name: 'Secondary Pihole', job: { id: 2, tag_id: 2, name: 'Secondary restore job', schedule_cron: '* * * * *', enabled: true, created_at: nowIso, updated_at: nowIso }, target_runs: [{ id: 22, run_id: 2, target_id: 43, status: 'success', operation: 'restore', started_at: nowIso, finished_at: nowIso }] },
    ]), { status: 200 })
  }
  // Get single run with target_runs for expansion
  if (String(url).match(/\/runs\/1$/)) {
    return new Response(JSON.stringify({
      id: 1,
      job_id: 1,
      status: 'success',
      operation: 'backup',
      started_at: nowIso,
      finished_at: nowIso,
      job: { id: 1, tag_id: 1, name: 'Daily pihole backup', schedule_cron: '* * * * *', enabled: true, created_at: nowIso, updated_at: nowIso },
      display_job_name: 'Primary Pihole Restore',
      display_tag_name: 'Primary Pihole',
      target_runs: [
        {
          id: 11,
          run_id: 1,
          target_id: 42,
          status: 'success',
          operation: 'backup',
          started_at: nowIso,
          finished_at: nowIso,
          artifact_path: '/backups/pihole/2025-08-10/pihole.zip',
          artifact_bytes: 12345,
          sha256: '0f' + 'a'.repeat(62),

        },
      ],
    }), { status: 200 })
  }
  // Targets list used for name mapping (can be empty)
  if (url.endsWith('/targets/')) {
    return new Response(JSON.stringify([
      { id: 42, name: 'Primary Pihole', slug: 'primary-pihole', plugin_name: 'pihole', profile_id: 'primary-dns', configured: true, group_id: null, created_at: nowIso, updated_at: nowIso },
      { id: 43, name: 'Secondary Pihole', slug: 'secondary-pihole', plugin_name: 'pihole', profile_id: 'secondary-dns', configured: true, group_id: null, created_at: nowIso, updated_at: nowIso },
    ]), { status: 200 })
  }
  if (url.endsWith('/tags/')) {
    return new Response(JSON.stringify([
      { id: 1, slug: 'primary-pihole', display_name: 'Primary Pihole', created_at: nowIso, updated_at: nowIso },
      { id: 2, slug: 'secondary-pihole', display_name: 'Secondary Pihole', created_at: nowIso, updated_at: nowIso },
    ]), { status: 200 })
  }
  return new Response('not found', { status: 404 })
}))

const fetchSpy = global.fetch as unknown as ReturnType<typeof vi.fn>

beforeEach(() => {
  HTMLDialogElement.prototype.showModal = function () { this.open = true }
  HTMLDialogElement.prototype.close = function () { this.open = false }
  nowIso = new Date().toISOString()
  fetchSpy.mockClear()
})

function wrapper(children: ReactNode) {
  const qc = new QueryClient()
  return (
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        {children}
      </MemoryRouter>
    </QueryClientProvider>
  )
}

describe('RunsPage', () => {
  afterEach(cleanup)

  it('renders runs table', async () => {
    render(wrapper(<RunsPage />))
    await screen.findAllByText('Past Runs')
    expect(await screen.findByRole('row', { name: /Daily pihole backup/ })).toHaveTextContent('success')
    const restored = await screen.findByRole('row', { name: /Secondary Pihole Restore/ })
    fireEvent.click(within(restored).getByRole('button', { name: 'View' }))
    expect(screen.getByRole('dialog')).toHaveTextContent('Historical import result')
    expect(screen.getByText('restore')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /restore/i })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Close' }))
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('shows the actual queued status and includes queued runs in filters', async () => {
    fetchSpy.mockResolvedValueOnce(Response.json([
      { id: 5, job_id: 7, status: 'queued', started_at: nowIso, display_job_name: 'Pilot' },
    ]))
    render(wrapper(<RunsPage />))
    const row = await screen.findByRole('row', { name: /Pilot/ })
    expect(row).toHaveTextContent(/queued/i)
    fireEvent.change(screen.getByLabelText('Status'), { target: { value: 'queued' } })
    await waitFor(() => expect(fetchSpy.mock.calls.some(([url]) => url.includes('/runs/?status=queued'))).toBe(true))
  })

  it('makes older history available after the first twenty runs', async () => {
    fetchSpy.mockResolvedValueOnce(Response.json(Array.from({ length: 21 }, (_, id) => ({
      id, status: 'success', started_at: nowIso, display_job_name: 'Schedule ' + id,
    }))))
    render(wrapper(<RunsPage />))
    fireEvent.click(await screen.findByRole('button', { name: 'Show older runs' }))
    expect(screen.getByText('Schedule 20')).toBeInTheDocument()
  })

  it('applies filters and calls API with query', async () => {
    render(wrapper(<RunsPage />))
    // open status select and choose failed (first instance)
    const statusSel = (await screen.findAllByLabelText('Status'))[0]
    fireEvent.change(statusSel, { target: { value: 'failed' } })
    await waitFor(() => {
      const called = fetchSpy.mock.calls.some((args: unknown[]) => String(args[0]).includes('/runs/?status=failed'))
      expect(called).toBe(true)
    })
  })

  it('sets default times for date-only selections', async () => {
    fetchSpy.mockClear()
    render(wrapper(<RunsPage />))

    const startInput = (await screen.findAllByLabelText('From'))[0] as HTMLInputElement
    const endInput = (await screen.findAllByLabelText('To'))[0] as HTMLInputElement

    // With date-only inputs, values are YYYY-MM-DD
    fireEvent.change(startInput, { target: { value: '2024-01-02' } })
    fireEvent.change(endInput, { target: { value: '2024-01-03' } })

    await waitFor(() => {
      expect(startInput.value).toBe('2024-01-02')
      expect(endInput.value).toBe('2024-01-03')
      const url = fetchSpy.mock.calls.map(([url]) => String(url)).find((url) => url.includes('end_date'))
      const params = new URL(url!, 'http://localhost').searchParams
      expect(params.get('start_date')).toBe(new Date('2024-01-02T00:00:00').toISOString())
      expect(params.get('end_date')).toBe(new Date('2024-01-03T23:59:59.999').toISOString())
    })
  })

  it('does not show an Artifact column; details modal shows artifact info', async () => {
    render(wrapper(<RunsPage />))
    await screen.findAllByText('Past Runs')
    // Before expanding, Artifact header should not be present anywhere
    expect(screen.queryByText('Artifact')).toBeNull()

    // Expand the first run row
    const expandBtn = (await screen.findAllByRole('button', { name: 'Expand' }))[0]
    fireEvent.click(expandBtn)

    // In expanded rows, there is no Artifact column; artifact details are shown in a modal
    // Open the target run details modal
    const target = await screen.findByRole('row', { name: /1\/1 Primary Pihole/ })
    fireEvent.click(within(target).getByRole('button', { name: 'View' }))

    expect(screen.getByText('/backups/pihole/2025-08-10/pihole.zip')).toBeInTheDocument()
    expect(screen.getByText('12.1 KB (12,345 bytes)')).toBeInTheDocument()
    expect(screen.getByText('0f' + 'a'.repeat(62))).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /restore/i })).not.toBeInTheDocument()
    expect(screen.queryByLabelText('Destination Target')).not.toBeInTheDocument()
  })
})
