import { describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query'
import { consoleApi } from '../console/api'
import { SessionBoundary } from './SessionBoundary'

function ProtectedRead() {
  const { data } = useQuery({ queryKey: ['console', 'services'], queryFn: consoleApi.listServices })
  return <div>{data ? 'loaded' : 'waiting'}</div>
}

describe('SessionBoundary', () => {
  it('clears cached data and asks for a new login after 401', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(
      new Response(JSON.stringify({ detail: 'Authentication required' }), { status: 401 }),
    )
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    client.setQueryData(['console', 'services'], { services: [{ name: 'Private' }] })

    render(
      <QueryClientProvider client={client}>
        <SessionBoundary>
          <ProtectedRead />
        </SessionBoundary>
      </QueryClientProvider>,
    )

    expect(await screen.findByRole('heading', { name: 'Session expired' })).toBeInTheDocument()
    expect(screen.getByText(/Check Activity before starting another backup/)).toBeInTheDocument()
    await waitFor(() => {
      expect(client.getQueryData(['console', 'services'])).toBeUndefined()
    })
  })
})
