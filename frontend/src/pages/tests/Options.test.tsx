import React from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import { ConfirmProvider } from '../../components/ConfirmProvider'
import type { RetentionPreviewResult } from '../../api/client'
import { formatLocalDateTime } from '../../lib/dates'
import OptionsPage from '../Options'

const policy = JSON.stringify({
  rules: [
    { unit: 'day', window: 7, keep: 1 },
    { unit: 'week', window: 4, keep: 1 },
    { unit: 'month', window: 6, keep: 1 },
  ],
})

const eligiblePreview: RetentionPreviewResult = {
  preview_id: 'prev-2026-001',
  observed_at: '2026-12-29T08:15:30Z',
  policy_revision: 'rev-42',
  suspension_reason: null,
  targets_processed: 2,
  keep_count: 2,
  delete_count: 1,
  held_bytes: 3 * 1024 * 1024,
  free_bytes: 10 * 1024 * 1024 * 1024,
  failed_count: 0,
  items: [
    { id: 101, target_id: 7, bytes: 2 * 1024 * 1024, decision: 'keep', reason: 'protected_floor' },
    { id: 102, target_id: 7, bytes: 1 * 1024 * 1024, decision: 'keep', reason: 'within_daily_window' },
    { id: 103, target_id: 9, bytes: 512 * 1024, decision: 'delete', reason: 'outside_retention_window' },
  ],
}

function response(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

type FetchMockOptions = {
  preview?: () => Response | Promise<Response>
  run?: (body: unknown) => Response | Promise<Response>
  initialPolicy?: string | null
}

function stubRetentionFetch(options: FetchMockOptions = {}) {
  let savedPolicy = options.initialPolicy !== undefined ? options.initialPolicy : policy
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = input.toString()
    if (url === '/api/v1/settings/') {
      if (init?.method === 'PUT') {
        savedPolicy = JSON.parse(String(init.body)).global_retention_policy_json
      }
      return response({
        id: 1,
        global_retention_policy_json: savedPolicy,
        created_at: '2026-12-29T00:00:00Z',
        updated_at: '2026-12-29T00:00:00Z',
      })
    }
    if (url === '/api/v1/settings/retention/preview' && init?.method === 'POST') {
      return options.preview ? options.preview() : response(eligiblePreview)
    }
    if (url === '/api/v1/settings/retention/run' && init?.method === 'POST') {
      const parsed = init.body ? JSON.parse(String(init.body)) : null
      return options.run ? options.run(parsed) : response(eligiblePreview)
    }
    return new Response('not found', { status: 404 })
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

function renderPage() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  })
  return render(
    <QueryClientProvider client={client}>
      <ConfirmProvider>
        <OptionsPage />
      </ConfirmProvider>
    </QueryClientProvider>,
  )
}

describe('Options retention cleanup', () => {
  beforeEach(() => {
    Object.defineProperty(window, 'matchMedia', {
      writable: true,
      value: vi.fn().mockReturnValue({
        matches: false,
        addListener: vi.fn(),
        removeListener: vi.fn(),
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
      }),
    })
  })

  afterEach(() => {
    cleanup()
    vi.unstubAllGlobals()
  })

  it('shows unavailable retention settings when policy lookup fails', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(null, { status: 503 })))
    renderPage()
    expect(await screen.findByRole('alert')).toHaveTextContent(/retention settings/i)
    expect(screen.queryByRole('button', { name: 'Save Retention Settings' })).toBeNull()
  })

  it('replaces static suspension with protected floor guidance and displays full preview details', async () => {
    const fetchMock = stubRetentionFetch()
    renderPage()
    await screen.findAllByRole('spinbutton')

    expect(screen.queryByText(/cleanup is suspended/i)).not.toBeInTheDocument()
    expect(screen.getByText(/protected floor/i)).toBeInTheDocument()
    expect(fetchMock).toHaveBeenCalledTimes(1)

    fireEvent.click(screen.getByRole('button', { name: 'Preview Cleanup' }))

    expect(await screen.findByText('prev-2026-001')).toBeInTheDocument()
    expect(screen.getByText('rev-42')).toBeInTheDocument()
    expect(screen.getByText(formatLocalDateTime(eligiblePreview.observed_at))).toBeInTheDocument()
    expect(screen.getByText('3 MB')).toBeInTheDocument()
    expect(screen.getByText('10 GB')).toBeInTheDocument()
    expect(screen.getByText('512 KB')).toBeInTheDocument()
    expect(screen.getByText('101')).toBeInTheDocument()
    expect(screen.getByText('103')).toBeInTheDocument()
    expect(screen.getByText('protected_floor')).toBeInTheDocument()
    expect(screen.getByText('outside_retention_window')).toBeInTheDocument()
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/v1/settings/retention/preview',
      expect.objectContaining({ method: 'POST' }),
    )
  })

  it('disables preview and cleanup while edits are unsaved and clears stale preview on save', async () => {
    const fetchMock = stubRetentionFetch()
    renderPage()
    const inputs = await screen.findAllByRole('spinbutton')

    fireEvent.click(screen.getByRole('button', { name: 'Preview Cleanup' }))
    expect(await screen.findByText('prev-2026-001')).toBeInTheDocument()

    fireEvent.change(inputs[0], { target: { value: '8' } })
    expect(screen.getByRole('button', { name: 'Preview Cleanup' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Run Cleanup' })).toBeDisabled()

    fireEvent.click(screen.getByRole('button', { name: 'Save Retention Settings' }))

    await waitFor(() => {
      expect(screen.queryByText('prev-2026-001')).not.toBeInTheDocument()
    })
    const updatedPolicy = JSON.parse(policy)
    updatedPolicy.rules[0].window = 8
    expect(fetchMock).toHaveBeenCalledWith('/api/v1/settings/', expect.objectContaining({
      method: 'PUT',
      body: JSON.stringify({ global_retention_policy_json: JSON.stringify(updatedPolicy) }),
    }))
    expect(
      fetchMock.mock.calls.filter(([url]) => url === '/api/v1/settings/retention/run'),
    ).toHaveLength(0)
  })

  it('blocks cleanup when nothing is eligible and displays Unavailable when free space is null', async () => {
    const emptyEligiblePreview: RetentionPreviewResult = {
      preview_id: 'prev-none-001',
      observed_at: '2026-12-29T09:00:00Z',
      policy_revision: 'rev-43',
      suspension_reason: null,
      targets_processed: 1,
      keep_count: 2,
      delete_count: 0,
      held_bytes: 4 * 1024 * 1024,
      free_bytes: null,
      failed_count: 0,
      items: [
        { id: 201, target_id: 3, bytes: 2 * 1024 * 1024, decision: 'keep', reason: 'protected_floor' },
        { id: 202, target_id: 3, bytes: 2 * 1024 * 1024, decision: 'keep', reason: 'last_proven_point' },
      ],
    }
    const fetchMock = stubRetentionFetch({
      preview: () => response(emptyEligiblePreview),
    })
    renderPage()
    await screen.findAllByRole('spinbutton')

    fireEvent.click(screen.getByRole('button', { name: 'Preview Cleanup' }))

    expect(await screen.findByText('prev-none-001')).toBeInTheDocument()
    expect(screen.getByText('Unavailable')).toBeInTheDocument()
    expect(screen.getByText('last_proven_point')).toBeInTheDocument()
    expect(screen.getByRole('status')).toHaveTextContent(/no backups are eligible for deletion/i)
    const runBtn = screen.getByRole('button', { name: 'Run Cleanup' })
    expect(runBtn).toBeDisabled()
    fireEvent.click(runBtn)
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(
      fetchMock.mock.calls.filter(([url]) => url === '/api/v1/settings/retention/run'),
    ).toHaveLength(0)
  })

  it('reconciles interrupted cleanup only after explicit confirmation and never requests new expiry', async () => {
    const preview: RetentionPreviewResult = {
      ...eligiblePreview,
      delete_count: 0, reconcile_count: 2,
      items: eligiblePreview.items.slice(0, 2).map((item) => ({ ...item, reason: 'Incomplete expiry needs reconciliation' })),
    }
    const request = stubRetentionFetch({
      preview: () => response(preview),
      run: () => response({
        ...preview,
        reconcile_count: 0, keep_count: 1, delete_count: 1,
        items: [
          { ...preview.items[0], reason: 'Intact copy retained after interrupted expiry' },
          { ...preview.items[1], decision: 'deleted', reason: 'Recovered interrupted expiry' },
        ],
      }),
    })
    renderPage()
    await screen.findAllByRole('spinbutton')
    fireEvent.click(screen.getByRole('button', { name: 'Preview Cleanup' }))
    const recover = await screen.findByRole('button', { name: 'Reconcile Cleanup' })
    expect(screen.getByRole('status')).toHaveTextContent(/2 interrupted deletions/i)
    fireEvent.click(recover)
    const dialog = await screen.findByRole('dialog', { name: 'Reconcile interrupted cleanup' })
    expect(dialog).toHaveTextContent(/intact backup files.*kept/i)
    expect(dialog).toHaveTextContent(/metadata/i)
    expect(dialog).toHaveTextContent(/no additional backup files will be deleted/i)
    expect(dialog).not.toHaveTextContent('Delete 0 backups')
    const cancel = within(dialog).getByRole('button', { name: 'Cancel' })
    expect(cancel).toHaveFocus()
    fireEvent.click(cancel)
    expect(request.mock.calls.some(([url]) => url === '/api/v1/settings/retention/run')).toBe(false)
    fireEvent.click(recover)
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Reconcile 2 items' }))
    await screen.findByRole('heading', { name: 'Cleanup Result' })
    expect(screen.getByRole('status')).toHaveTextContent(/reconciliation finished/i)
    expect(screen.getByRole('status')).not.toHaveTextContent(/deleted 1 backup/i)
    const calls = request.mock.calls.filter(([url]) => url === '/api/v1/settings/retention/run')
    expect(calls).toHaveLength(1)
    expect(calls[0][1]?.body).toBe(JSON.stringify({ preview_id: preview.preview_id }))
  })

  it('names both reconciliation and new deletion in a mixed cleanup confirmation', async () => {
    stubRetentionFetch({ preview: () => response({ ...eligiblePreview, reconcile_count: 1 }) })
    renderPage()
    await screen.findAllByRole('spinbutton')
    fireEvent.click(screen.getByRole('button', { name: 'Preview Cleanup' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Run Cleanup' }))
    const dialog = await screen.findByRole('dialog')
    expect(dialog).toHaveTextContent(/permanently delete 1 backup/i)
    expect(dialog).toHaveTextContent(/reconcile 1 interrupted deletion/i)
    expect(dialog).toHaveTextContent(/intact backup files.*kept/i)
    expect(within(dialog).getByRole('button', { name: 'Cancel' })).toHaveFocus()
  })

  it('displays server suspension reason and blocks cleanup when preview is suspended', async () => {
    const suspendedPreview: RetentionPreviewResult = {
      ...eligiblePreview,
      preview_id: 'prev-susp-001',
      suspension_reason: 'Backup mount verification failed',
    }
    stubRetentionFetch({ preview: () => response(suspendedPreview) })
    renderPage()
    await screen.findAllByRole('spinbutton')

    fireEvent.click(screen.getByRole('button', { name: 'Preview Cleanup' }))

    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent(/cleanup is suspended/i)
    expect(alert).toHaveTextContent('Backup mount verification failed')
    expect(alert).toHaveTextContent(/preview cleanup again/i)
    expect(screen.getByRole('button', { name: 'Run Cleanup' })).toBeDisabled()
  })

  it('requires explicit ConfirmProvider confirmation with Cancel first and focused, and sends no run on cancel', async () => {
    const fetchMock = stubRetentionFetch()
    renderPage()
    await screen.findAllByRole('spinbutton')

    fireEvent.click(screen.getByRole('button', { name: 'Preview Cleanup' }))
    expect(await screen.findByText('prev-2026-001')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Run Cleanup' }))

    const dialog = await screen.findByRole('dialog')
    const buttons = within(dialog).getAllByRole('button')
    expect(buttons[0]).toHaveTextContent('Cancel')
    expect(buttons[0]).toHaveFocus()
    expect(buttons[1]).toHaveTextContent('Delete 1 backup')

    fireEvent.click(buttons[0])
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(
      fetchMock.mock.calls.filter(([url]) => url === '/api/v1/settings/retention/run'),
    ).toHaveLength(0)
  })

  it('runs cleanup with preview_id after confirmation and reports deleted items, failure counts, and next action', async () => {
    const runResponse: RetentionPreviewResult = {
      preview_id: 'prev-2026-001',
      observed_at: '2026-12-29T08:16:00Z',
      policy_revision: 'rev-42',
      suspension_reason: null,
      targets_processed: 2,
      keep_count: 2,
      delete_count: 1,
      held_bytes: 3 * 1024 * 1024,
      free_bytes: 11 * 1024 * 1024 * 1024,
      failed_count: 1,
      items: [
        { id: 101, target_id: 7, bytes: 2 * 1024 * 1024, decision: 'keep', reason: 'protected_floor' },
        { id: 103, target_id: 9, bytes: 512 * 1024, decision: 'deleted', reason: 'outside_retention_window' },
        { id: 104, target_id: 9, bytes: 256 * 1024, decision: 'failed', reason: 'unlink_permission_denied' },
      ],
    }
    const fetchMock = stubRetentionFetch({
      run: () => response(runResponse),
    })
    renderPage()
    await screen.findAllByRole('spinbutton')

    fireEvent.click(screen.getByRole('button', { name: 'Preview Cleanup' }))
    expect(await screen.findByText('prev-2026-001')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Run Cleanup' }))
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Delete 1 backup' }))

    expect(await screen.findByRole('heading', { name: 'Cleanup Result' })).toBeInTheDocument()
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/v1/settings/retention/run',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({ preview_id: 'prev-2026-001' }),
      }),
    )
    expect(screen.getByText('11 GB')).toBeInTheDocument()
    expect(screen.getByText('104')).toBeInTheDocument()
    expect(screen.getByText('256 KB')).toBeInTheDocument()
    expect(screen.getByText('unlink_permission_denied')).toBeInTheDocument()
    const failureAlert = screen.getByRole('alert')
    expect(failureAlert).toHaveTextContent(/1 backup item failed/i)
    expect(failureAlert).toHaveTextContent(/preview cleanup again/i)
    expect(screen.queryByRole('button', { name: 'Run Cleanup' })).not.toBeInTheDocument()
  })

  it('clears stale preview and requires re-preview when run returns 409 without leaking diagnostics', async () => {
    let previewCalls = 0
    stubRetentionFetch({
      preview: () => {
        previewCalls += 1
        return response({
          ...eligiblePreview,
          preview_id: previewCalls === 1 ? 'prev-stale-1' : 'prev-fresh-2',
        })
      },
      run: () => response({ detail: 'private internal lock token' }, 409),
    })
    renderPage()
    await screen.findAllByRole('spinbutton')

    fireEvent.click(screen.getByRole('button', { name: 'Preview Cleanup' }))
    expect(await screen.findByText('prev-stale-1')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Run Cleanup' }))
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Delete 1 backup' }))

    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent(/preview is stale/i)
    expect(alert).toHaveTextContent(/run preview cleanup again/i)
    expect(alert).not.toHaveTextContent(/private internal lock token/i)
    expect(screen.queryByText('prev-stale-1')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Run Cleanup' })).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Preview Cleanup' }))
    expect(await screen.findByText('prev-fresh-2')).toBeInTheDocument()
  })

  it('clears prior preview and shows unmistakable pending status while a fresh preview is in flight', async () => {
    let callCount = 0
    let resolveSecond!: (value: Response) => void
    stubRetentionFetch({
      preview: () => {
        callCount += 1
        if (callCount === 1) return response(eligiblePreview)
        return new Promise<Response>((resolve) => {
          resolveSecond = resolve
        })
      },
    })
    renderPage()
    await screen.findAllByRole('spinbutton')

    fireEvent.click(screen.getByRole('button', { name: 'Preview Cleanup' }))
    expect(await screen.findByText('prev-2026-001')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Preview Cleanup' }))
    expect(await screen.findByRole('status')).toHaveTextContent(/evaluating retention policy/i)
    expect(screen.queryByText('prev-2026-001')).not.toBeInTheDocument()

    resolveSecond(response({ ...eligiblePreview, preview_id: 'prev-2026-002' }))
    expect(await screen.findByText('prev-2026-002')).toBeInTheDocument()
  })
})
