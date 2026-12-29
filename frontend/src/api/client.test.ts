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
