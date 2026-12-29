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

  it('shows Groq API key instructions and supported model dropdown for tenant admins', async () => {
    window.localStorage.setItem('admin_token', 'tenant-token')
    const fetchMock = vi.fn(async (url, options) => {
      const target = String(url)
      if (target.endsWith('/auth/admin/me')) {
        return new Response(
          JSON.stringify({
            id: 2,
            email: 'owner@example.com',
            role: 'admin',
            is_super_admin: false,
            organization_name: 'Example Org',
            llm_model: null,
            llm_api_key_configured: false,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        )
      }
      if (target.endsWith('/admin/llm-settings/models')) {
        return new Response(
          JSON.stringify([
            { id: 'openai/gpt-oss-20b', label: 'OpenAI GPT-OSS 20B (openai/gpt-oss-20b)' },
            { id: 'openai/gpt-oss-120b', label: 'OpenAI GPT-OSS 120B (openai/gpt-oss-120b)' },
          ]),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        )
      }
      if (target.endsWith('/admin/llm-settings') && options?.method === 'PUT') {
        return new Response(
          JSON.stringify({ model: 'openai/gpt-oss-20b', api_key_configured: true }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        )
      }
      return new Response(JSON.stringify([]), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      })
    })
    vi.stubGlobal('fetch', fetchMock)

    render(<App />)

    expect(await screen.findByText(/Bring your own Groq API key/i)).toBeInTheDocument()
    const modelSelect = screen.getByLabelText('Model')
    expect(modelSelect.tagName).toBe('SELECT')
    expect(
      await screen.findByRole('option', { name: 'OpenAI GPT-OSS 20B (openai/gpt-oss-20b)' }),
    ).toBeInTheDocument()

    const keyInput = screen.getByLabelText('Groq API key')
    expect(keyInput).toHaveAttribute('placeholder', 'Enter your Groq API key (gsk_...)')

    fireEvent.change(modelSelect, { target: { value: 'openai/gpt-oss-20b' } })
    fireEvent.change(keyInput, { target: { value: 'gsk_test_key' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save LLM settings' }))

    expect(await screen.findByText('LLM settings saved.')).toBeInTheDocument()
    const putCall = fetchMock.mock.calls.find(
      ([url, options]) => String(url).endsWith('/admin/llm-settings') && options?.method === 'PUT',
    )
    expect(putCall).toBeTruthy()
    expect(JSON.parse(putCall[1].body)).toEqual({
      model: 'openai/gpt-oss-20b',
      api_key: 'gsk_test_key',
    })
  })

  it('lets a new organization register and shows pending approval status', async () => {
    const fetchMock = vi.fn(async (url, options) => {
      const target = String(url)
      if (target.endsWith('/auth/admin/register') && options?.method === 'POST') {
        return new Response(JSON.stringify({ access_token: 'pending-token' }), {
          status: 201,
          headers: { 'Content-Type': 'application/json' },
        })
      }
      if (target.endsWith('/auth/admin/me')) {
        return new Response(
          JSON.stringify({
            id: 5,
            email: 'neworg@example.com',
            role: 'admin',
            is_super_admin: false,
            organization_name: 'New Org',
            organization_approval_status: 'pending',
            llm_model: null,
            llm_api_key_configured: false,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        )
      }
      return new Response(JSON.stringify([]), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      })
    })
    vi.stubGlobal('fetch', fetchMock)

    render(<App />)

    fireEvent.click(screen.getByRole('button', { name: 'New organization? Add your organization' }))
    fireEvent.change(screen.getByLabelText('Organization name'), { target: { value: 'New Org' } })
    fireEvent.change(screen.getByLabelText('Admin email'), {
      target: { value: 'neworg@example.com' },
    })
    fireEvent.change(screen.getByLabelText('Password'), {
      target: { value: 'super-secret-password' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Add organization' }))

    expect(
      await screen.findByRole('heading', { name: 'Organization pending approval' }),
    ).toBeInTheDocument()
    expect(screen.getByText(/is pending for super admin approval/i)).toBeInTheDocument()
    const registerCall = fetchMock.mock.calls.find(
      ([url, options]) =>
        String(url).endsWith('/auth/admin/register') && options?.method === 'POST',
    )
    expect(registerCall).toBeTruthy()
    expect(JSON.parse(registerCall[1].body)).toEqual({
      organization_name: 'New Org',
      email: 'neworg@example.com',
      password: 'super-secret-password',
    })
  })
})
