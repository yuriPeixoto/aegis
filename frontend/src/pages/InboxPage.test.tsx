import { http, HttpResponse } from 'msw'
import { screen, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import i18n from '../lib/i18n'
import { makeTicket, makeTicketList } from '../test/fixtures'
import { renderApp, signIn } from '../test/renderApp'
import { server } from '../test/server'

const t = i18n.t.bind(i18n)

/** Query strings of every /v1/tickets list request the inbox made. */
function recordTicketListRequests(items = [makeTicket()]): URLSearchParams[] {
  const requests: URLSearchParams[] = []
  server.use(
    http.get('/v1/tickets', ({ request }) => {
      const params = new URL(request.url).searchParams
      requests.push(params)
      return HttpResponse.json(makeTicketList(items))
    }),
  )
  return requests
}

const lastRequest = (requests: URLSearchParams[]) => requests[requests.length - 1]

describe('InboxPage', () => {
  beforeEach(() => signIn())

  it('lists the tickets of my queue', async () => {
    const requests = recordTicketListRequests([
      makeTicket({ id: 1, subject: 'First ticket' }),
      makeTicket({ id: 2, subject: 'Second ticket', external_id: 'SUP-2026-0002' }),
    ])

    renderApp('/')

    expect(await screen.findByText('First ticket')).toBeInTheDocument()
    expect(screen.getByText('Second ticket')).toBeInTheDocument()
    await vi.waitFor(() => expect(lastRequest(requests).get('assigned_to_user_id')).toBe('1'))
  })

  it('switching queue changes the request', async () => {
    const requests = recordTicketListRequests()
    const { user } = renderApp('/')
    await screen.findByText('Report export fails')

    await user.click(screen.getByRole('button', { name: t('inbox.queue.unassigned') }))

    await vi.waitFor(() => expect(lastRequest(requests).get('unassigned')).toBe('true'))
    expect(lastRequest(requests).get('assigned_to_user_id')).toBeNull()
  })

  it('a search orders by relevance, and Fila goes back to the queue order', async () => {
    const requests = recordTicketListRequests()
    const { user } = renderApp('/')
    await screen.findByText('Report export fails')
    expect(screen.queryByRole('button', { name: t('inbox.sort.relevance') })).not.toBeInTheDocument()

    await user.type(screen.getByPlaceholderText(t('inbox.searchPlaceholder')), 'export')

    const relevance = await screen.findByRole('button', { name: t('inbox.sort.relevance') })
    const queue = screen.getByRole('button', { name: t('inbox.sort.queue') })
    expect(relevance).toHaveAttribute('aria-pressed', 'true')
    expect(queue).toHaveAttribute('aria-pressed', 'false')
    await vi.waitFor(() => {
      expect(lastRequest(requests).get('search')).toBe('export')
      expect(lastRequest(requests).get('sort')).toBe('relevance')
    })

    await user.click(queue)

    expect(queue).toHaveAttribute('aria-pressed', 'true')
    await vi.waitFor(() => expect(lastRequest(requests).get('sort')).toBe('default'))
  })

  it('the stalled list (?stalled=1) has its own scope and badge', async () => {
    const since = new Date(Date.now() - 5 * 86_400_000 - 60_000).toISOString()
    const requests = recordTicketListRequests([makeTicket({ stalled_since: since })])

    renderApp('/?stalled=1')

    expect(await screen.findByText(t('inbox.stalled.scope'))).toBeInTheDocument()
    expect(await screen.findByText(t('inbox.stalled.badge', { count: 5 }))).toBeInTheDocument()
    await vi.waitFor(() => expect(lastRequest(requests).get('stalled')).toBe('true'))
  })

  it('opens the ticket detail from the list', async () => {
    recordTicketListRequests([makeTicket({ id: 42, subject: 'Open me' })])
    const { user, router } = renderApp('/')

    await user.click(await screen.findByText('Open me'))

    expect(router.state.location.pathname).toBe('/tickets/42')
    const main = await screen.findByRole('main')
    expect(await within(main).findByText('Report export fails')).toBeInTheDocument()
  })
})
