import { http, HttpResponse } from 'msw'
import { screen } from '@testing-library/react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { makeTicket, makeTicketList } from '../test/fixtures'
import { renderWithProviders, signIn } from '../test/renderApp'
import { server } from '../test/server'
import { useMe } from './useAuth'
import { useInboundNotifications } from './useInboundNotifications'

class FakeNotification {
  static permission: NotificationPermission = 'granted'
  static requestPermission = vi.fn(async () => FakeNotification.permission)
  static shown: FakeNotification[] = []

  onclick: (() => void) | null = null
  close = vi.fn()

  constructor(
    public title: string,
    public options: NotificationOptions,
  ) {
    FakeNotification.shown.push(this)
  }
}

function Harness() {
  useInboundNotifications()
  const queryClient = useQueryClient()
  const { data: me } = useMe()
  const { data: tickets } = useQuery({ queryKey: ['tickets-notify'], enabled: false })
  return (
    <>
      {me && tickets ? <p>ready</p> : null}
      <button type="button" onClick={() => queryClient.refetchQueries({ queryKey: ['tickets-notify'] })}>
        poll
      </button>
    </>
  )
}

describe('useInboundNotifications', () => {
  afterEach(() => {
    FakeNotification.shown = []
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('clicking the OS notification of a new urgent ticket opens that ticket', async () => {
    vi.stubGlobal('Notification', FakeNotification)
    // jsdom has no window.focus(); the click handler brings the tab forward first
    vi.spyOn(window, 'focus').mockImplementation(() => {})
    signIn()
    let items = [makeTicket({ id: 1, priority: 'low' })]
    server.use(http.get('/v1/tickets', () => HttpResponse.json(makeTicketList(items))))

    const { user, router } = renderWithProviders(<Harness />, '/inbox')

    // First poll only records what exists: no notification on page open
    await screen.findByText('ready')
    expect(FakeNotification.shown).toHaveLength(0)

    items = [...items, makeTicket({ id: 77, priority: 'urgent', subject: 'Server down' })]
    await user.click(screen.getByRole('button', { name: 'poll' }))

    await vi.waitFor(() => expect(FakeNotification.shown).toHaveLength(1))
    const [notification] = FakeNotification.shown
    expect(notification.options.body).toBe('Server down')

    notification.onclick?.()

    await vi.waitFor(() => expect(router.state.location.pathname).toBe('/tickets/77'))
    expect(notification.close).toHaveBeenCalled()
  })
})
