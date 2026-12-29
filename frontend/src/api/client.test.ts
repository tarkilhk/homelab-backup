import { afterEach, expect, it, vi } from 'vitest'
import { api } from './client'

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

it('uses only the current session CSRF token on unsafe same-origin requests', async () => {
  const cookie = vi.spyOn(document, 'cookie', 'get').mockReturnValue('other=private; __Host-hb-csrf=first')
  const request = vi.fn<typeof fetch>(async () => Response.json({}))
  vi.stubGlobal('fetch', request)

  await api.listJobs()
  await api.runJobNow(8)
  cookie.mockReturnValue('__Host-hb-csrf=rotated; other=private')
  await api.updateJob(8, { enabled: false })
  await api.deleteJob(8)
  await api.previewRetention()

  expect(request.mock.calls.map(([, init]) => new Headers(init?.headers).get('X-HB-CSRF')))
    .toEqual([null, 'first', 'rotated', 'rotated', 'rotated'])
  for (const [url, init] of request.mock.calls) {
    expect(url).toMatch(/^\/api\/v1\//)
    expect(init).toMatchObject({ cache: 'no-store', mode: 'same-origin', redirect: 'error' })
    expect(new Headers(init?.headers).get('X-HB-Session-CSRF')).toBeNull()
  }
})

it('keeps the session usable after forbidden writes without displaying proxy diagnostics', async () => {
  const request = vi.fn<typeof fetch>()
    .mockResolvedValueOnce(new Response('private diagnostic', { status: 403 }))
    .mockResolvedValueOnce(Response.json([]))
  vi.stubGlobal('fetch', request)

  await expect(api.runJobNow(8)).rejects.toMatchObject({
    status: 403,
    message: 'Action denied. Check your permissions or sign in again.',
  })
  await expect(api.listJobs()).resolves.toEqual([])
  expect(request.mock.calls[1][1]?.signal?.aborted).toBe(false)
})

it('does not copy nested server diagnostics into errors shown by the UI', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({
    detail: [{ input: 'private diagnostic' }],
  }, { status: 500 })))
  await expect(api.listJobs()).rejects.toMatchObject({
    status: 500,
    message: 'Request failed (500).',
  })
})

it('does not display fragments of an invalid success response', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => new Response('private diagnostic')))
  await expect(api.listJobs()).rejects.toThrow('The server returned an invalid response.')
})

it('sends retention preview and run requests with preview_id JSON body, optional pair query, and CSRF header', async () => {
  vi.spyOn(document, 'cookie', 'get').mockReturnValue('__Host-hb-csrf=ret-csrf')
  const previewPayload = {
    preview_id: 'prev-001',
    observed_at: '2026-12-29T08:00:00Z',
    policy_revision: 'rev-7',
    suspension_reason: null,
    targets_processed: 1,
    keep_count: 2,
    delete_count: 1,
    held_bytes: 2048,
    free_bytes: 1048576,
    failed_count: 0,
    items: [
      { id: 10, target_id: 34, bytes: 1024, decision: 'keep' as const, reason: 'protected_floor' },
      { id: 11, target_id: 34, bytes: 1024, decision: 'delete' as const, reason: 'outside_retention_window' },
    ],
  }
  const runPayload = {
    ...previewPayload,
    items: [
      { id: 10, target_id: 34, bytes: 1024, decision: 'keep' as const, reason: 'protected_floor' },
      { id: 11, target_id: 34, bytes: 1024, decision: 'deleted' as const, reason: 'outside_retention_window' },
    ],
  }
  const request = vi.fn<typeof fetch>()
    .mockResolvedValueOnce(Response.json(previewPayload))
    .mockResolvedValueOnce(Response.json(previewPayload))
    .mockResolvedValueOnce(Response.json(runPayload))
    .mockResolvedValueOnce(Response.json(runPayload))
  vi.stubGlobal('fetch', request)

  await expect(api.previewRetention()).resolves.toEqual(previewPayload)
  await expect(api.previewRetention(12, 34)).resolves.toEqual(previewPayload)
  await expect(api.runRetention('prev-001')).resolves.toEqual(runPayload)
  await expect(api.runRetention('prev-001', 12, 34)).resolves.toEqual(runPayload)

  expect(request).toHaveBeenNthCalledWith(1, '/api/v1/settings/retention/preview', expect.objectContaining({
    method: 'POST',
    mode: 'same-origin',
    redirect: 'error',
    cache: 'no-store',
  }))
  expect(request).toHaveBeenNthCalledWith(2, '/api/v1/settings/retention/preview?job_id=12&target_id=34', expect.objectContaining({
    method: 'POST',
  }))
  expect(request).toHaveBeenNthCalledWith(3, '/api/v1/settings/retention/run', expect.objectContaining({
    method: 'POST',
    body: JSON.stringify({ preview_id: 'prev-001' }),
  }))
  expect(request).toHaveBeenNthCalledWith(4, '/api/v1/settings/retention/run?job_id=12&target_id=34', expect.objectContaining({
    method: 'POST',
    body: JSON.stringify({ preview_id: 'prev-001' }),
  }))
  for (const [, init] of request.mock.calls) {
    expect(new Headers(init?.headers).get('X-HB-CSRF')).toBe('ret-csrf')
  }
})

it('preserves 409 status on stale retention run without exposing server diagnostics or aborting session', async () => {
  const request = vi.fn<typeof fetch>()
    .mockResolvedValueOnce(Response.json({ detail: 'private stale diagnostic' }, { status: 409 }))
    .mockResolvedValueOnce(Response.json([]))
  vi.stubGlobal('fetch', request)

  await expect(api.runRetention('prev-stale')).rejects.toMatchObject({
    status: 409,
    message: 'Request failed (409).',
  })
  await expect(api.listJobs()).resolves.toEqual([])
  expect(request.mock.calls[1][1]?.signal?.aborted).toBe(false)
})
