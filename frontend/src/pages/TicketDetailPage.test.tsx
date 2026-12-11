import { http, HttpResponse } from 'msw'
import { screen } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import i18n from '../lib/i18n'
import { makeMessage, makeTicketDetail } from '../test/fixtures'
import { renderApp, signIn } from '../test/renderApp'
import { server } from '../test/server'

const t = i18n.t.bind(i18n)

describe('TicketDetailPage', () => {
  beforeEach(() => signIn())

  it('shows the ticket and its conversation', async () => {
    server.use(
      http.get('/v1/tickets/42/messages', () =>
        HttpResponse.json([
          makeMessage({ id: 1, body: 'The export button does nothing.', author_name: 'Customer' }),
          makeMessage({
            id: 2,
            direction: 'outbound',
            body: 'We are looking into it.',
            author_name: 'Ana Agent',
            author_user_id: 1,
          }),
        ]),
      ),
    )

    renderApp('/tickets/42')

    expect(await screen.findByText('Report export fails')).toBeInTheDocument()
    expect(screen.getByText('SUP-2026-0042', { exact: false })).toBeInTheDocument()
    expect(await screen.findByText('The export button does nothing.')).toBeInTheDocument()
    expect(screen.getByText('We are looking into it.')).toBeInTheDocument()
  })

  it('offers only the transitions allowed from the current status', async () => {
    renderApp('/tickets/42')

    expect(
      await screen.findByRole('button', { name: t('status.action.startProgress') }),
    ).toBeInTheDocument()
    expect(screen.getByRole('button', { name: t('status.action.cancel') })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: t('status.action.close') })).not.toBeInTheDocument()
  })

  it('a closed ticket offers no transition', async () => {
    server.use(
      http.get('/v1/tickets/42', () => HttpResponse.json(makeTicketDetail({ status: 'closed' }))),
    )

    renderApp('/tickets/42')

    await screen.findByText('Report export fails')
    expect(
      screen.queryByRole('button', { name: t('status.action.startProgress') }),
    ).not.toBeInTheDocument()
  })

  it('starting the work sends the new status', async () => {
    let sentBody: unknown = null
    server.use(
      http.patch('/v1/tickets/42/status', async ({ request }) => {
        sentBody = await request.json()
        return HttpResponse.json(makeTicketDetail({ status: 'in_progress' }))
      }),
    )
    const { user } = renderApp('/tickets/42')

    await user.click(await screen.findByRole('button', { name: t('status.action.startProgress') }))

    await vi.waitFor(() => expect(sentBody).toEqual({ status: 'in_progress' }))
  })

  it('opening the ticket marks it read', async () => {
    let markedRead = false
    server.use(
      http.post('/v1/me/notifications/read-ticket/42', () => {
        markedRead = true
        return new HttpResponse(null, { status: 204 })
      }),
    )

    renderApp('/tickets/42')

    await screen.findByText('Report export fails')
    await vi.waitFor(() => expect(markedRead).toBe(true))
    expect(localStorage.getItem('ticket-viewed-42')).not.toBeNull()
  })

  it('a ticket that does not exist says so and leads back to the inbox', async () => {
    let ticketRequests = 0
    let messageRequests = 0
    server.use(
      http.get('/v1/tickets/99999', () => {
        ticketRequests += 1
        return HttpResponse.json({ detail: 'Ticket not found' }, { status: 404 })
      }),
      http.get('/v1/tickets/99999/messages', () => {
        messageRequests += 1
        return HttpResponse.json({ detail: 'Ticket not found' }, { status: 404 })
      }),
      http.post('/v1/me/notifications/read-ticket/99999', () => new HttpResponse(null, { status: 404 })),
    )

    const { router, user } = renderApp('/tickets/99999')

    expect(
      await screen.findByText(t('inbox.detail.notFound.title', { ref: '99999' })),
    ).toBeInTheDocument()
    expect(ticketRequests).toBe(1)
    expect(messageRequests).toBeLessThanOrEqual(1)

    await user.click(screen.getByRole('button', { name: t('inbox.detail.goToInbox') }))
    await vi.waitFor(() => expect(router.state.location.pathname).toBe('/'))
  })

  it('an address that is not a ticket number is not found, without asking the API', async () => {
    let apiCalls = 0
    server.use(
      http.all('/v1/tickets/abc*', () => {
        apiCalls += 1
        return HttpResponse.json({}, { status: 422 })
      }),
      http.post('/v1/me/notifications/read-ticket/*', () => {
        apiCalls += 1
        return new HttpResponse(null, { status: 204 })
      }),
    )

    renderApp('/tickets/abc')

    expect(await screen.findByText(t('inbox.detail.notFound.title', { ref: 'abc' }))).toBeInTheDocument()
    expect(apiCalls).toBe(0)
  })

  it('a server error offers to try again, and trying again shows the ticket', async () => {
    let failing = true
    server.use(
      http.get('/v1/tickets/42', () =>
        failing
          ? HttpResponse.json({ detail: 'boom' }, { status: 500 })
          : HttpResponse.json(makeTicketDetail()),
      ),
    )

    const { user } = renderApp('/tickets/42')

    const retry = await screen.findByRole('button', { name: t('inbox.detail.loadError.retry') })
    expect(screen.getByText(t('inbox.detail.loadError.title'))).toBeInTheDocument()

    failing = false
    await user.click(retry)

    expect(await screen.findByText('Report export fails')).toBeInTheDocument()
  })
})
