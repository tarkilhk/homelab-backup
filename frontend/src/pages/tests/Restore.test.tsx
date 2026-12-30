import { describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { matchRoutes, MemoryRouter } from 'react-router-dom'
import { consoleApi } from '../../console/api'
import ConsoleShell from '../../console/ConsoleShell'
import { getRoutes } from '../../routes'

describe('Production restore restrictions and unified navigation', () => {
  it('routes a direct restore URL to the catch-all page', () => {
    expect(matchRoutes(getRoutes(), '/restore')?.at(-1)?.route.path).toBe('*')
  })

  it('offers Services, Activity, and Settings without a restore link or legacy editors', () => {
    vi.spyOn(consoleApi, 'listServices').mockResolvedValue({
      server_time: '2026-06-01T00:00:00Z',
      display_timezone: 'Asia/Singapore',
      services: [],
      unscheduled_profiles: [],
      missing_workers: [],
      workers: [],
    })
    vi.spyOn(consoleApi, 'getSession').mockResolvedValue({ actor: 'alice', role: 'operator' })
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })

    render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <ConsoleShell>
            <div>body</div>
          </ConsoleShell>
        </MemoryRouter>
      </QueryClientProvider>,
    )

    expect(screen.getAllByRole('link', { name: 'Services' })[0]).toHaveAttribute('href', '/')
    expect(screen.getAllByRole('link', { name: 'Activity' })[0]).toHaveAttribute('href', '/activity')
    expect(screen.getAllByRole('link', { name: 'Settings' })[0]).toHaveAttribute('href', '/settings')
    expect(screen.queryByRole('link', { name: /restore/i })).not.toBeInTheDocument()
    expect(screen.queryByRole('link', { name: /groups/i })).not.toBeInTheDocument()
    expect(screen.queryByRole('link', { name: /tags/i })).not.toBeInTheDocument()
    expect(screen.queryByRole('link', { name: /maintenance/i })).not.toBeInTheDocument()
  })

  it('has no restore submission method', () => {
    expect(consoleApi).not.toHaveProperty('restore')
    expect(consoleApi).not.toHaveProperty('restoreTargetRun')
  })
})
