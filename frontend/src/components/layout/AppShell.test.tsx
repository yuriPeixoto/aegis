import { http, HttpResponse } from 'msw'
import { screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { hardNavigate } from '../../lib/browser'
import { renderApp, signIn } from '../../test/renderApp'
import { server } from '../../test/server'

vi.mock('../../lib/browser', () => ({ hardNavigate: vi.fn() }))

describe('AppShell', () => {
  it('without a session, a ticket link goes to login and keeps the way back', async () => {
    const { router } = renderApp('/tickets/42')

    await vi.waitFor(() => expect(router.state.location.pathname).toBe('/login'))
    expect(router.state.location.search).toBe('?next=%2Ftickets%2F42')
  })

  it('with an expired token, ends the session on the first 401', async () => {
    signIn()
    window.history.replaceState(null, '', '/tickets/42')
    server.use(http.get('/v1/auth/me', () => new HttpResponse(null, { status: 401 })))

    renderApp('/tickets/42')

    await vi.waitFor(() => expect(hardNavigate).toHaveBeenCalledWith('/login?next=%2Ftickets%2F42'))
  })

  it('with a session, shows the app around the page', async () => {
    signIn()

    renderApp('/')

    expect(await screen.findByText('Report export fails')).toBeInTheDocument()
    expect(screen.getByText('Ana Agent')).toBeInTheDocument()
  })
})
