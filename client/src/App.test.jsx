import { fireEvent, render, screen } from '@testing-library/react'
import { beforeEach, describe, expect, it } from 'vitest'
import App from './App'

describe('App authentication portal', () => {
  beforeEach(() => {
    window.localStorage.clear()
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
})
