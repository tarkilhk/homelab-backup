import React from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import OptionsPage from '../Options'

const policy = JSON.stringify({
  rules: [
    { unit: 'day', window: 7, keep: 1 },
    { unit: 'week', window: 4, keep: 1 },
    { unit: 'month', window: 6, keep: 1 },
  ],
})

function response(body: unknown) {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { 'content-type': 'application/json' },
  })
}

function renderPage() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  })
  return render(
    <QueryClientProvider client={client}>
      <OptionsPage />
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
    let savedPolicy = policy
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (input.toString() !== '/api/v1/settings/') return new Response('not found', { status: 404 })
      if (init?.method === 'PUT') {
        savedPolicy = JSON.parse(String(init.body)).global_retention_policy_json
      }
      return response({
        id: 1,
        global_retention_policy_json: savedPolicy,
        created_at: new Date().toISOString(),
        updated_at: new Date().toISOString(),
      })
    }))
  })

  afterEach(() => {
    cleanup()
    vi.unstubAllGlobals()
  })

  it('warns that cleanup is suspended and storage may fill even with a saved policy', async () => {
    renderPage()
    await screen.findAllByRole('spinbutton')

    const warning = screen.getByRole('note')
    expect(warning).toHaveTextContent(/cleanup is suspended/i)
    expect(warning).toHaveTextContent(/storage may fill/i)
    expect(screen.queryByRole('button', { name: /cleanup/i })).not.toBeInTheDocument()
    expect(screen.queryByText(/cleanup runs after each backup/i)).not.toBeInTheDocument()
    expect(fetch).toHaveBeenCalledTimes(1)
  })

  it('saves a policy change without requesting a preview or cleanup', async () => {
    renderPage()
    const inputs = await screen.findAllByRole('spinbutton')
    fireEvent.change(inputs[0], { target: { value: '8' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save Retention Settings' }))

    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(3))
    const updatedPolicy = JSON.parse(policy)
    updatedPolicy.rules[0].window = 8
    expect(fetch).toHaveBeenCalledWith('/api/v1/settings/', expect.objectContaining({
      method: 'PUT',
      body: JSON.stringify({ global_retention_policy_json: JSON.stringify(updatedPolicy) }),
    }))
    expect(vi.mocked(fetch).mock.calls.every(([url]) => url === '/api/v1/settings/')).toBe(true)
    expect(screen.getByRole('note')).toHaveTextContent(/cleanup is suspended/i)
  })
})
