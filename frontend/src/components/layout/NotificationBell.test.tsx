import { http, HttpResponse } from 'msw'
import { screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import i18n from '../../lib/i18n'
import { makeNotification } from '../../test/fixtures'
import { renderWithProviders, signIn } from '../../test/renderApp'
import { server } from '../../test/server'
import { NotificationBell } from './NotificationBell'

const t = i18n.t.bind(i18n)

function withNotifications(count: number, notifications = [makeNotification()]) {
  server.use(
    http.get('/v1/me/notifications/unread-count', () => HttpResponse.json({ count })),
    http.get('/v1/me/notifications', () => HttpResponse.json(notifications)),
  )
}

describe('NotificationBell', () => {
  it('shows the unread count on the bell and in the tab title', async () => {
    signIn()
    withNotifications(3)

    renderWithProviders(<NotificationBell />)

    expect(await screen.findByText('3')).toBeInTheDocument()
    await vi.waitFor(() => expect(document.title).toBe('(3) Aegis'))
  })

  it('caps the badge at 99+', async () => {
    withNotifications(120)

    renderWithProviders(<NotificationBell />)

    expect(await screen.findByText('99+')).toBeInTheDocument()
  })

  it('no badge and an empty list when there is nothing new', async () => {
    withNotifications(0, [])
    const { user } = renderWithProviders(<NotificationBell />)

    await user.click(screen.getByTitle(t('notifications.bell.title')))

    expect(await screen.findByText(t('notifications.bell.empty'))).toBeInTheDocument()
    expect(document.title).toBe('Aegis')
  })

  it('clicking a notification marks it read and opens the ticket', async () => {
    let markedRead: string | null = null
    withNotifications(1, [makeNotification({ id: 9, ticket_id: 42 })])
    server.use(
      http.patch('/v1/me/notifications/:id/read', ({ params }) => {
        markedRead = String(params.id)
        return new HttpResponse(null, { status: 204 })
      }),
    )
    const { user, router } = renderWithProviders(<NotificationBell />)

    await user.click(screen.getByTitle(t('notifications.bell.title')))
    await user.click(await screen.findByText('Report export fails'))

    await vi.waitFor(() => expect(markedRead).toBe('9'))
    expect(router.state.location.pathname).toBe('/tickets/42')
  })

  it('mark all as read', async () => {
    let markedAll = false
    withNotifications(2)
    server.use(
      http.post('/v1/me/notifications/read-all', () => {
        markedAll = true
        return new HttpResponse(null, { status: 204 })
      }),
    )
    const { user } = renderWithProviders(<NotificationBell />)

    await user.click(screen.getByTitle(t('notifications.bell.title')))
    await user.click(await screen.findByText(t('notifications.bell.markAllRead')))

    await vi.waitFor(() => expect(markedAll).toBe(true))
  })
})
