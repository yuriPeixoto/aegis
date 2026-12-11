import type { Page, Route } from '@playwright/test'
import {
  aboutInfo,
  makeMessage,
  makeTicket,
  makeTicketDetail,
  makeTicketList,
  makeUser,
  source,
} from '../src/test/fixtures'

export const TOKEN_STORAGE_KEY = 'aegis_token'

interface MockApiOptions {
  /** The token in the browser is no longer accepted (expired overnight). */
  sessionExpired?: boolean
}

const json = (route: Route, body: unknown, status = 200) =>
  route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) })

/**
 * Answers /v1 like the API would for one agent with two tickets. Any request
 * not listed fails the test: unhandled ones are collected in `unhandled`.
 */
export async function mockApi(page: Page, options: MockApiOptions = {}) {
  const unhandled: string[] = []
  let loggedIn = !options.sessionExpired
  const tickets = [
    makeTicket({ id: 42, subject: 'Report export fails' }),
    makeTicket({ id: 43, subject: 'Driver app login', external_id: 'SUP-2026-0043', priority: 'low' }),
  ]

  await page.route('**/v1/**', async (route) => {
    const request = route.request()
    const { pathname } = new URL(request.url())
    const method = request.method()
    const path = pathname.replace(/^\/v1/, '')

    if (method === 'POST' && path === '/auth/login') {
      loggedIn = true
      return json(route, { access_token: 'smoke-token', must_change_password: false })
    }
    if (!loggedIn) return json(route, { detail: 'Invalid or expired token' }, 401)

    if (method === 'GET') {
      if (path === '/auth/me') return json(route, makeUser())
      if (path === '/about') return json(route, aboutInfo)
      if (path === '/sources') return json(route, [source])
      if (path === '/users') return json(route, [makeUser()])
      if (['/views', '/tags', '/canned-responses', '/me/notifications'].includes(path)) {
        return json(route, [])
      }
      if (path === '/me/notifications/unread-count') return json(route, { count: 0 })
      if (path === '/tickets') return json(route, makeTicketList(tickets))
      const detail = path.match(/^\/tickets\/(\d+)$/)
      if (detail) {
        const ticket = tickets.find((item) => item.id === Number(detail[1]))
        return ticket ? json(route, makeTicketDetail(ticket)) : json(route, { detail: 'Not found' }, 404)
      }
      if (/^\/tickets\/\d+\/messages$/.test(path)) {
        return json(route, [makeMessage({ body: 'The export button does nothing.' })])
      }
      if (/^\/tickets\/\d+\/(attachments|notes)$/.test(path)) return json(route, [])
    }
    if (method === 'POST' && /^\/me\/notifications\/read-ticket\/\d+$/.test(path)) {
      return route.fulfill({ status: 204 })
    }

    unhandled.push(`${method} ${pathname}`)
    return json(route, { detail: 'not mocked in the smoke test' }, 501)
  })

  return { unhandled }
}
