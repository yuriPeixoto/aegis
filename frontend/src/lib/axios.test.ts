import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { server } from '../test/server'
import { api, authorizedFetch } from './axios'
import { hardNavigate } from './browser'
import { TOKEN_STORAGE_KEY } from './session'

vi.mock('./browser', () => ({ hardNavigate: vi.fn() }))

describe('expired session', () => {
  beforeEach(() => {
    vi.mocked(hardNavigate).mockClear()
    localStorage.setItem(TOKEN_STORAGE_KEY, 'expired-token')
    window.history.replaceState(null, '', '/tickets/42')
  })

  it('a 401 from the API drops the token and goes to login, back to the open ticket', async () => {
    server.use(http.get('/v1/tickets/42', () => new HttpResponse(null, { status: 401 })))

    await expect(api.get('/tickets/42')).rejects.toMatchObject({ response: { status: 401 } })

    expect(localStorage.getItem(TOKEN_STORAGE_KEY)).toBeNull()
    expect(hardNavigate).toHaveBeenCalledWith('/login?next=%2Ftickets%2F42')
  })

  it('a wrong password stays on the login form', async () => {
    window.history.replaceState(null, '', '/login')
    server.use(http.post('/v1/auth/login', () => new HttpResponse(null, { status: 401 })))

    await expect(api.post('/auth/login', { email: 'a@b.c', password: 'x' })).rejects.toBeTruthy()

    expect(hardNavigate).not.toHaveBeenCalled()
  })

  it('other errors keep the session', async () => {
    server.use(http.get('/v1/tickets/42', () => new HttpResponse(null, { status: 500 })))

    await expect(api.get('/tickets/42')).rejects.toBeTruthy()

    expect(localStorage.getItem(TOKEN_STORAGE_KEY)).toBe('expired-token')
    expect(hardNavigate).not.toHaveBeenCalled()
  })

  it('sends the token on every request', async () => {
    let authorization: string | null = null
    server.use(
      http.get('/v1/tickets/42', ({ request }) => {
        authorization = request.headers.get('Authorization')
        return HttpResponse.json({})
      }),
    )

    await api.get('/tickets/42')

    expect(authorization).toBe('Bearer expired-token')
  })

  it('a 401 on an attachment download (raw fetch) also goes to login', async () => {
    server.use(http.get('/v1/attachments/7/download', () => new HttpResponse(null, { status: 401 })))

    // Node's fetch needs an absolute URL; the browser resolves the relative one
    const response = await authorizedFetch(`${window.location.origin}/v1/attachments/7/download`)

    expect(response.status).toBe(401)
    expect(hardNavigate).toHaveBeenCalledWith('/login?next=%2Ftickets%2F42')
  })
})
