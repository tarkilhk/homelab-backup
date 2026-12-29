import { describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import { matchRoutes, MemoryRouter } from 'react-router-dom'
import { api } from '../../api/client'
import Sidebar from '../../components/Sidebar'
import { getRoutes } from '../../routes'

describe('Production restore restrictions', () => {
  it('routes a direct restore URL to the catch-all page', () => {
    expect(matchRoutes(getRoutes(), '/restore')?.at(-1)?.route.path).toBe('*')
  })

  it('offers run history without a restore link', () => {
    render(<MemoryRouter><Sidebar /></MemoryRouter>)
    expect(screen.getByRole('link', { name: 'Runs' })).toHaveAttribute('href', '/runs')
    expect(screen.queryByRole('link', { name: /restore/i })).not.toBeInTheDocument()
  })

  it('has no restore submission method', () => {
    expect(api).not.toHaveProperty('restoreTargetRun')
  })
})
