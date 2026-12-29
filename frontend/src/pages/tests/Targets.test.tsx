import { describe, it, expect, vi, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, cleanup } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { ConfirmProvider } from '../../components/ConfirmProvider'
import type { Target } from '../../api/client'
import TargetsPage from '../Targets'

const profiles = [
  { profile_id: 'office-db', plugin_name: 'postgresql' },
  { profile_id: 'billing', plugin_name: 'invoiceninja' },
]
const target = {
  id: 1,
  name: 'Invoices',
  slug: 'invoices',
  plugin_name: 'invoiceninja',
  profile_id: null,
  configured: false,
  group_id: null,
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
}

function renderPage({
  listProfiles = () => Response.json(profiles),
  probe = () => Response.json({ ok: true }),
  save = () => Response.json({ ...target, configured: true, profile_id: 'billing' }),
  targets = [] as Target[],
} = {}) {
  const request = vi.fn(async (url: string, init?: RequestInit) => {
    if (url === '/api/v1/plugins/profiles') return listProfiles()
    if (url === '/api/v1/targets/' && !init?.method) return Response.json(targets)
    if (url === '/api/v1/targets/1' && init?.method === 'DELETE') return new Response(null, { status: 204 })
    if (url.endsWith('/tags')) return Response.json([{ tag: { display_name: 'Finance' } }])
    if (url.endsWith('/schedules')) return Response.json([])
    if (url.endsWith('/test')) return probe()
    if (init?.method === 'POST' || init?.method === 'PUT') return save()
    return new Response('Unexpected request', { status: 404 })
  })
  vi.stubGlobal('fetch', request)
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <MemoryRouter>
      <QueryClientProvider client={qc}>
        <ConfirmProvider><TargetsPage /></ConfirmProvider>
      </QueryClientProvider>
    </MemoryRouter>,
  )
  return request
}

async function chooseBilling() {
  await screen.findByRole('option', { name: /billing.*invoiceninja/i })
  fireEvent.change(screen.getByLabelText('Approved profile'), { target: { value: 'billing' } })
}

describe('TargetsPage', () => {
  afterEach(() => {
    cleanup()
    vi.unstubAllGlobals()
  })

  it('probes and creates with the selected profile ID only', async () => {
    const request = renderPage()
    expect(await screen.findByText(/no targets yet/i)).toBeInTheDocument()
    fireEvent.click(screen.getByLabelText('Add Target'))
    expect(screen.queryByText(/plugin config/i)).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Test connection' })).toBeDisabled()
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Invoices' } })
    await chooseBilling()
    fireEvent.click(screen.getByRole('button', { name: 'Test connection' }))
    expect(await screen.findByText('Connection verified.')).toBeInTheDocument()
    expect(request).toHaveBeenCalledWith('/api/v1/plugins/invoiceninja/test', expect.objectContaining({
      method: 'POST', body: JSON.stringify({ profile_id: 'billing' }),
    }))
    fireEvent.click(screen.getByRole('button', { name: 'Create' }))
    await waitFor(() => expect(request).toHaveBeenCalledWith('/api/v1/targets/', expect.objectContaining({
      method: 'POST', body: JSON.stringify({ name: 'Invoices', profile_id: 'billing' }),
    })))
    expect(request.mock.calls.some(([url]) => url.endsWith('/schema'))).toBe(false)
  })

  it('explains how archiving affects future backups and keeps existing history', async () => {
    const request = renderPage({ targets: [target] })
    fireEvent.click(await screen.findByRole('button', { name: 'Archive target Invoices' }))
    const dialog = await screen.findByRole('dialog', { name: 'Archive target' })
    expect(dialog).toHaveTextContent(/exclude.*Invoices.*future backups/i)
    expect(dialog).toHaveTextContent(/keep.*backup.*run history/i)
    expect(screen.getByRole('button', { name: 'Cancel' })).toHaveFocus()
    fireEvent.click(screen.getByRole('button', { name: 'Archive target' }))
    await waitFor(() => expect(request).toHaveBeenCalledWith('/api/v1/targets/1', expect.objectContaining({
      method: 'DELETE',
    })))
  })

  it('reveals target tags by tap without hovering', async () => {
    renderPage({ targets: [target] })
    const button = await screen.findByRole('button', { name: 'Tags for Invoices' })
    fireEvent.click(button)
    expect(await screen.findByText('Finance')).toBeVisible()
    fireEvent.click(button)
    expect(screen.queryByText('Finance')).toBeNull()
  })

  it('flags unbound targets and allows binding through Edit', async () => {
    const request = renderPage({ targets: [target] })
    expect(await screen.findByText(/unbound/i)).toBeInTheDocument()
    fireEvent.click(screen.getByLabelText('Edit'))
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled()
    await chooseBilling()
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(request).toHaveBeenCalledWith('/api/v1/targets/1', expect.objectContaining({
      method: 'PUT', body: JSON.stringify({ name: 'Invoices', profile_id: 'billing' }),
    })))
  })

  it('keeps the assigned profile on edit and clears probe feedback when switching', async () => {
    renderPage({
      targets: [{ ...target, configured: true, profile_id: 'billing' }],
      probe: () => Response.json({ ok: false, error: 'Source access denied' }),
    })
    fireEvent.doubleClick(await screen.findByText('Invoices'))
    await screen.findByRole('option', { name: /billing.*invoiceninja/i })
    expect(screen.getByLabelText('Approved profile')).toHaveValue('billing')
    fireEvent.click(screen.getByRole('button', { name: 'Test connection' }))
    expect(await screen.findByText('Source access denied')).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('Approved profile'), { target: { value: 'office-db' } })
    expect(screen.queryByText('Source access denied')).not.toBeInTheDocument()
    fireEvent.keyDown(window, { key: 'Escape' })
    expect(screen.queryByLabelText('Name')).not.toBeInTheDocument()
  })

  it('keeps rejected probe diagnostics out of the operator view', async () => {
    renderPage({ probe: () => new Response('private diagnostic', { status: 422 }) })
    fireEvent.click(screen.getByLabelText('Add Target'))
    await chooseBilling()
    fireEvent.click(screen.getByRole('button', { name: 'Test connection' }))
    expect(await screen.findByRole('alert')).toHaveTextContent(/could not test/i)
    expect(screen.queryByText(/private diagnostic/i)).not.toBeInTheDocument()
  })

  it('explains an empty profile list without a manual configuration fallback', async () => {
    renderPage({ listProfiles: () => Response.json([]) })
    fireEvent.click(screen.getByLabelText('Add Target'))
    expect(await screen.findByText(/no approved profiles/i)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Create' })).toBeDisabled()
    expect(screen.getByLabelText('Approved profile')).toBeDisabled()
    expect(screen.queryByText(/plugin config/i)).not.toBeInTheDocument()
  })

  it('allows retrying failed discovery and keeps server diagnostics private', async () => {
    const listProfiles = vi.fn(() => Response.json(profiles))
      .mockReturnValueOnce(new Response('private diagnostic', { status: 503 }))
    renderPage({ listProfiles, save: () => new Response('private diagnostic', { status: 422 }) })
    fireEvent.click(screen.getByLabelText('Add Target'))
    fireEvent.click(await screen.findByRole('button', { name: 'Retry' }))
    await chooseBilling()
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Invoices' } })
    fireEvent.click(screen.getByRole('button', { name: 'Create' }))
    expect(await screen.findByRole('alert')).toHaveTextContent(/save/i)
    expect(screen.queryByText(/private diagnostic/i)).not.toBeInTheDocument()
  })
})
