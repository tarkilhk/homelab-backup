import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider, useMutation } from '@tanstack/react-query'
import { api } from '../api/client'
import { SessionBoundary } from './SessionBoundary'

function PrivateJob() {
  const run = useMutation({ mutationFn: api.runJobNow })
  return <button onClick={() => run.mutate(11)}>Run private job</button>
}

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

it('clears private data on expiry during an operation, cancels reads and never replays the write', async () => {
  vi.spyOn(document, 'cookie', 'get').mockReturnValue('__Host-hb-csrf=valid')
  const request = vi.fn<typeof fetch>(async (url, init) => {
    if (url === '/api/v1/jobs/11/run') return new Response('private diagnostic', { status: 401 })
    return new Promise<Response>((_, reject) => {
      init?.signal?.addEventListener('abort', () => reject(new Error('read cancelled')))
    })
  })
  vi.stubGlobal('fetch', request)
  const client = new QueryClient()
  client.setQueryData(['jobs'], ['private job'])
  render(
    <QueryClientProvider client={client}>
      <SessionBoundary><PrivateJob /></SessionBoundary>
    </QueryClientProvider>,
  )
  const pending = api.listTargetTags(3).catch((error: Error) => error.message)
  fireEvent.click(screen.getByRole('button', { name: 'Run private job' }))

  const warning = await screen.findByRole('alert')
  expect(warning).toHaveTextContent(/session expired/i)
  expect(warning).toHaveTextContent(/check.*runs.*before/i)
  expect(screen.getByRole('link', { name: 'Sign in again' })).toHaveAttribute('href', '/')
  expect(document.body).not.toHaveTextContent(/private/i)
  expect(client.getQueryData(['jobs'])).toBeUndefined()
  expect(client.getMutationCache().getAll()).toHaveLength(0)
  expect(await pending).toBe('read cancelled')
  expect(request.mock.calls.map(([url]) => url)).toEqual(['/api/v1/targets/3/tags', '/api/v1/jobs/11/run'])
})
