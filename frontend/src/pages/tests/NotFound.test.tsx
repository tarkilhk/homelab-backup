import { describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createMemoryRouter, RouterProvider } from 'react-router-dom'
import { consoleApi } from '../../console/api'
import { getRoutes } from '../../routes'

describe('NotFoundPage', () => {
  it('renders 404 for unknown routes inside the unified console', async () => {
    vi.spyOn(consoleApi, 'getSession').mockResolvedValue({ actor: 'alice', role: 'operator' })
    vi.spyOn(consoleApi, 'listServices').mockResolvedValue({
      server_time: '2026-06-01T00:00:00Z',
      display_timezone: 'Asia/Singapore',
      services: [],
      unscheduled_profiles: [],
      missing_workers: [],
      workers: [],
    })
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const router = createMemoryRouter(getRoutes(), { initialEntries: ['/does-not-exist'] })

    render(
      <QueryClientProvider client={client}>
        <RouterProvider router={router} />
      </QueryClientProvider>,
    )

    expect(await screen.findByText(/Page not found/i)).toBeInTheDocument()
  })
})
