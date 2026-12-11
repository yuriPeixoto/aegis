import { http, HttpResponse } from 'msw'
import { screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import i18n from '../lib/i18n'
import { TOKEN_STORAGE_KEY } from '../lib/session'
import { makeTicketDetail } from '../test/fixtures'
import { renderApp } from '../test/renderApp'
import { server } from '../test/server'

const t = i18n.t.bind(i18n)

async function fillAndSubmit(user: ReturnType<typeof renderApp>['user']) {
  await user.type(screen.getByLabelText(t('login.emailLabel')), 'agent@example.test')
  await user.type(screen.getByLabelText(t('login.passwordLabel')), 'secret-password')
  await user.click(screen.getByRole('button', { name: t('login.submit') }))
}

describe('LoginPage', () => {
  it('signs in and opens the inbox', async () => {
    const { user, router } = renderApp('/login')

    await fillAndSubmit(user)

    expect(await screen.findByText('Report export fails')).toBeInTheDocument()
    expect(router.state.location.pathname).toBe('/')
    expect(localStorage.getItem(TOKEN_STORAGE_KEY)).toBe('test-token')
  })

  it('after a lost session, goes back to the ticket that was open', async () => {
    server.use(
      http.get('/v1/tickets/42', () =>
        HttpResponse.json(makeTicketDetail({ id: 42, subject: 'Ticket left open overnight' })),
      ),
    )
    const { user, router } = renderApp('/login?next=%2Ftickets%2F42')

    await fillAndSubmit(user)

    expect(await screen.findByText('Ticket left open overnight')).toBeInTheDocument()
    expect(router.state.location.pathname).toBe('/tickets/42')
  })

  it('ignores a next that leaves the app', async () => {
    const { user, router } = renderApp('/login?next=%2F%2Fevil.example%2F')

    await fillAndSubmit(user)

    expect(await screen.findByText('Report export fails')).toBeInTheDocument()
    expect(router.state.location.pathname).toBe('/')
  })

  it('shows the error on a wrong password and stays on the form', async () => {
    server.use(http.post('/v1/auth/login', () => new HttpResponse(null, { status: 401 })))
    const { user, router } = renderApp('/login')

    await fillAndSubmit(user)

    expect(await screen.findByText(t('login.error'))).toBeInTheDocument()
    expect(router.state.location.pathname).toBe('/login')
    expect(localStorage.getItem(TOKEN_STORAGE_KEY)).toBeNull()
  })

  it('sends a first-time user to change the password', async () => {
    server.use(
      http.post('/v1/auth/login', () =>
        HttpResponse.json({ access_token: 'test-token', must_change_password: true }),
      ),
    )
    const { user, router } = renderApp('/login')

    await fillAndSubmit(user)

    await vi.waitFor(() => expect(router.state.location.pathname).toBe('/change-password'))
  })
})
