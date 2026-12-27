import { fireEvent, render, screen } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import App from './App'

describe('App authentication portal', () => {
  beforeEach(() => {
    window.localStorage.clear()
    vi.unstubAllGlobals()
  })

  it('starts in the admin login view', () => {
    render(<App />)

    expect(screen.getByRole('heading', { name: 'AI Interview Portal' })).toBeInTheDocument()
    expect(screen.getByText('Admin portal')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Sign in' })).toBeInTheDocument()
  })

  it('switches to the candidate join view', () => {
    render(<App />)

    fireEvent.click(screen.getByRole('button', { name: 'Candidate? Join an interview' }))

    expect(screen.getByText('Candidate portal')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Join interview' })).toBeInTheDocument()
  })

  it('shows tenant admin management to the configured super admin', async () => {
    window.localStorage.setItem('admin_token', 'test-token')
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url) => {
        const responseBody = String(url).endsWith('/auth/admin/me')
          ? {
              id: 1,
              email: 'admin@einterview.com',
              role: 'super_admin',
              is_super_admin: true,
              organization_name: 'System Administration',
              llm_model: null,
              llm_api_key_configured: false,
            }
          : []
        return new Response(JSON.stringify(responseBody), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
      }),
    )

    render(<App />)

    expect(await screen.findByRole('heading', { name: 'Admin accounts' })).toBeInTheDocument()
    expect(screen.getByLabelText('Admin email')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Create admin' })).toBeInTheDocument()
  })
})
