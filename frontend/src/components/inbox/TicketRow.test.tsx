import { screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import i18n from '../../lib/i18n'
import { makeTicket } from '../../test/fixtures'
import { renderWithProviders } from '../../test/renderApp'
import { TicketRow } from './TicketRow'

const t = i18n.t.bind(i18n)
const DAY_MS = 86_400_000

describe('TicketRow', () => {
  it('shows subject, source, reference and badges', () => {
    renderWithProviders(
      <TicketRow
        ticket={makeTicket({
          assigned_to: { id: 3, name: 'Carla Souza' },
          checklist_progress: { done: 2, total: 5 },
          tags: [{ id: 1, name: 'Billing', color: '#ff0000', description: null }],
        })}
        onClick={() => {}}
      />,
    )

    expect(screen.getByText('Report export fails')).toBeInTheDocument()
    expect(screen.getByText('Fleet System')).toBeInTheDocument()
    expect(screen.getByText('#SUP-2026-0042')).toBeInTheDocument()
    expect(screen.getByText('Carla')).toBeInTheDocument()
    expect(screen.getByText('2/5')).toBeInTheDocument()
    expect(screen.getByText('Billing')).toBeInTheDocument()
  })

  it('opens the ticket on click', async () => {
    const onClick = vi.fn()
    const { user } = renderWithProviders(<TicketRow ticket={makeTicket()} onClick={onClick} />)

    await user.click(screen.getByText('Report export fails'))

    expect(onClick).toHaveBeenCalledOnce()
  })

  it('counts the days a ticket is stalled', () => {
    const since = new Date(Date.now() - 3 * DAY_MS - 60_000).toISOString()
    renderWithProviders(<TicketRow ticket={makeTicket({ stalled_since: since })} onClick={() => {}} />)

    expect(screen.getByText(t('inbox.stalled.badge', { count: 3 }))).toBeInTheDocument()
  })

  it('a ticket stalled since today says so', () => {
    const since = new Date(Date.now() - 60_000).toISOString()
    renderWithProviders(<TicketRow ticket={makeTicket({ stalled_since: since })} onClick={() => {}} />)

    expect(screen.getByText(t('inbox.stalled.badgeToday'))).toBeInTheDocument()
  })

  it('no stalled badge outside the stalled list', () => {
    renderWithProviders(<TicketRow ticket={makeTicket()} onClick={() => {}} />)

    expect(screen.queryByText(t('inbox.stalled.badgeToday'))).not.toBeInTheDocument()
  })

  it('highlights the search term in the subject', () => {
    const { container } = renderWithProviders(
      <TicketRow
        ticket={makeTicket({
          search_match: {
            field: 'subject',
            snippet: [
              { text: 'Report ', match: false },
              { text: 'export', match: true },
              { text: ' fails', match: false },
            ],
          },
        })}
        onClick={() => {}}
      />,
    )

    expect(container.querySelector('mark')).toHaveTextContent('export')
  })

  it('says where the term was found when it is not in the subject', () => {
    const { container } = renderWithProviders(
      <TicketRow
        ticket={makeTicket({
          search_match: {
            field: 'message',
            snippet: [
              { text: '…the ', match: false },
              { text: 'invoice', match: true },
              { text: ' is wrong', match: false },
            ],
          },
        })}
        onClick={() => {}}
      />,
    )

    expect(screen.getByText(t('inbox.searchMatch.message'))).toBeInTheDocument()
    expect(container.querySelector('mark')).toHaveTextContent('invoice')
  })

  it('marks a customer reply not seen yet', () => {
    renderWithProviders(
      <TicketRow ticket={makeTicket({ last_inbound_at: '2026-12-10T10:00:00Z' })} onClick={() => {}} />,
    )

    expect(screen.getByTitle('Nova mensagem do cliente')).toBeInTheDocument()
  })

  it('no unread dot once the ticket was opened after the reply', () => {
    localStorage.setItem('ticket-viewed-42', '2026-12-10T11:00:00Z')
    renderWithProviders(
      <TicketRow ticket={makeTicket({ last_inbound_at: '2026-12-10T10:00:00Z' })} onClick={() => {}} />,
    )

    expect(screen.queryByTitle('Nova mensagem do cliente')).not.toBeInTheDocument()
  })
})
