import type { Page, Route } from '@playwright/test'
import {
  aboutInfo,
  makeMessage,
  makeNotification,
  makeTicket,
  makeTicketDetail,
  makeTicketList,
  makeUser,
  source,
} from '../src/test/fixtures'

// Data and API mock for the visual comparison (README.md in this folder): one
// admin, four tickets, and what each screen asks for.

export const NOW = new Date('2026-12-02T14:30:00Z')
export const VIEWPORT = { width: 1440, height: 900 }
export const TOKEN_STORAGE_KEY = 'aegis_token'

const json = (route: Route, body: unknown, status = 200) =>
  route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) })

const businessHours = {
  work_days: [1, 2, 3, 4, 5],
  work_start: '08:00',
  work_end: '17:40',
  lunch_start: '12:00',
  lunch_end: '13:00',
  timezone: 'America/Cuiaba',
}
const holidays = [{ id: 1, date: '2026-12-25', description: 'Natal' }]

const users = [
  makeUser(),
  makeUser({
    id: 2,
    name: 'Bruno Lead',
    email: 'bruno@example.test',
    role: 'agent',
    is_senior: true,
  }),
  makeUser({
    id: 3,
    name: 'Carla Ops',
    email: 'carla@example.test',
    role: 'agent',
    is_active: false,
  }),
]
const tags = [
  { id: 1, name: 'Aegis', color: '#8B5CF6', description: null },
  { id: 2, name: 'Financeiro', color: '#22C55E', description: null },
]
const tickets = [
  makeTicket({
    id: 42,
    subject: 'Report export fails',
    tags: [tags[0]],
    sla_due_at: '2026-12-02T20:00:00Z',
    sla_status: 'on_time',
    assigned_to: { id: 1, name: 'Ana Agent' },
    checklist_progress: { done: 1, total: 3 },
  }),
  makeTicket({
    id: 43,
    subject: 'Driver app login',
    external_id: 'SUP-2026-0043',
    priority: 'low',
    type: 'question',
    status: 'in_progress',
  }),
  makeTicket({
    id: 44,
    subject: 'Fuel import duplicated rows',
    external_id: 'SUP-2026-0044',
    priority: 'urgent',
    type: 'support',
    sla_due_at: '2026-12-02T10:00:00Z',
    sla_status: 'overdue',
    tags: [tags[1]],
  }),
  makeTicket({
    id: 45,
    subject: 'New report for tyres',
    external_id: 'SUP-2026-0045',
    priority: 'medium',
    type: 'improvement',
    status: 'pending_closure',
  }),
]

const dashboardStats = {
  total_open: 12,
  overdue: 2,
  pending_closure: 1,
  unassigned: 3,
  opened_today: 4,
  resolved_today: 2,
  sla_compliance_pct: 91.5,
  mttr_hours: 6.2,
  auto_closed_30d: 5,
  tickets_with_open_checklist: 2,
  by_priority: [
    { priority: 'urgent', count: 1 },
    { priority: 'high', count: 4 },
    { priority: 'medium', count: 5 },
    { priority: 'low', count: 2 },
  ],
  by_client: [{ source_id: 1, name: 'Fleet System', open: 12 }],
  by_agent: [
    { user_id: 1, name: 'Ana Agent', open: 7, overdue: 1, resolved_period: 9 },
    { user_id: 2, name: 'Bruno Lead', open: 5, overdue: 1, resolved_period: 4 },
  ],
  overdue_tickets: [
    {
      id: 44,
      external_id: 'SUP-2026-0044',
      subject: 'Fuel import duplicated rows',
      priority: 'urgent',
      source_name: 'Fleet System',
      sla_due_at: '2026-12-02T10:00:00Z',
      assigned_to_name: null,
      hours_overdue: 4.5,
    },
  ],
  unassigned_tickets: [
    {
      id: 43,
      external_id: 'SUP-2026-0043',
      subject: 'Driver app login',
      priority: 'low',
      source_name: 'Fleet System',
      first_ingested_at: '2026-12-01T12:00:00Z',
    },
  ],
}

const slaSettings = {
  business_hours: businessHours,
  policies: [
    { priority: 'urgent', resolution_hours: 4, first_response_hours: 1 },
    { priority: 'high', resolution_hours: 8, first_response_hours: 4 },
    { priority: 'medium', resolution_hours: 24, first_response_hours: 8 },
    { priority: 'low', resolution_hours: 48, first_response_hours: 16 },
  ],
  holidays,
}

// Not "assigned": that type opens a blocking modal over every screen.
const notifications = [
  makeNotification({ type: 'mentioned' }),
  makeNotification({
    id: 2,
    type: 'mentioned',
    ticket_subject: 'Driver app login',
    read_at: '2026-12-01T13:00:00Z',
  }),
]

const EMPTY_LISTS = [
  '/views',
  '/canned-responses',
  '/clientes',
  '/modulos',
  '/escalation/rules',
  '/calendar/events',
  '/training-records',
]

const GET_RESPONSES: Record<string, unknown> = {
  '/auth/me': makeUser(),
  '/about': aboutInfo,
  '/sources': [source],
  '/users': users,
  '/tags': tags,
  '/me/notifications': notifications,
  '/me/notifications/unread-count': { count: 1 },
  '/tickets': makeTicketList(tickets),
  '/dashboard/stats': dashboardStats,
  '/dashboard/agent-monitor': { agents: [] },
  '/settings/sla': slaSettings,
  '/settings/calendar-reference': { business_hours: businessHours, holidays },
  '/settings/auto-close': {
    enabled: true,
    wait_days: 7,
    warning_days: 2,
    close_message: 'Fechado.',
    warning_message: 'Vai fechar.',
  },
}

/** Answers /v1 for the screens below; anything else is collected in `unhandled`. */
export async function mockApi(page: Page) {
  const unhandled: string[] = []
  // Web fonts load at random times: blocked, so every run uses the fallback font.
  await page.route(/fonts\.(googleapis|gstatic)\.com/, (route) => route.abort())
  await page.route('**/v1/**', async (route) => {
    const request = route.request()
    const { pathname } = new URL(request.url())
    const method = request.method()
    const path = pathname.replace(/^\/v1/, '')

    if (method === 'GET') {
      if (path in GET_RESPONSES) return json(route, GET_RESPONSES[path])
      if (EMPTY_LISTS.includes(path)) return json(route, [])
      const detail = path.match(/^\/tickets\/(\d+)$/)
      if (detail) {
        const ticket = tickets.find((item) => item.id === Number(detail[1]))
        return ticket
          ? json(route, makeTicketDetail(ticket))
          : json(route, { detail: 'Not found' }, 404)
      }
      if (/^\/tickets\/\d+\/messages$/.test(path)) {
        return json(route, [
          makeMessage({ body: 'The export button does nothing.' }),
          makeMessage({
            id: 2,
            direction: 'outbound',
            author_name: 'Ana Agent',
            author_user_id: 1,
            body: 'Looking into it. **Which month?**',
            created_at: '2026-12-01T13:00:00Z',
          }),
        ])
      }
      if (/^\/tickets\/\d+\/(attachments|notes)$/.test(path)) return json(route, [])
    }
    if (method === 'POST' && /^\/me\/notifications\/read-ticket\/\d+$/.test(path)) {
      return route.fulfill({ status: 204 })
    }
    unhandled.push(`${method} ${pathname}`)
    return json(route, { detail: 'not mocked in the visual comparison' }, 501)
  })
  return { unhandled }
}

export interface Screen {
  name: string
  path: string
  /** Text that shows once the screen has its data. */
  ready: string
  signedIn: boolean
}

export const screens: Screen[] = [
  { name: 'login', path: '/login', ready: 'Entrar', signedIn: false },
  { name: 'inbox', path: '/', ready: 'Fuel import duplicated rows', signedIn: true },
  { name: 'ticket', path: '/tickets/42', ready: 'The export button does nothing.', signedIn: true },
  {
    name: 'dashboard-overview',
    path: '/dashboard/overview',
    ready: 'Fleet System',
    signedIn: true,
  },
  { name: 'settings-users', path: '/settings/users', ready: 'Bruno Lead', signedIn: true },
  { name: 'settings-sources', path: '/settings/sources', ready: 'Fleet System', signedIn: true },
  { name: 'settings-tags', path: '/settings/tags', ready: 'Financeiro', signedIn: true },
  { name: 'settings-sla', path: '/settings/sla', ready: 'Natal', signedIn: true },
  { name: 'settings-autoclose', path: '/settings/autoclose', ready: 'Vai fechar.', signedIn: true },
  {
    name: 'settings-canned',
    path: '/settings/canned',
    ready: 'Nenhuma resposta pronta',
    signedIn: true,
  },
  {
    name: 'settings-escalation',
    path: '/settings/escalation',
    ready: 'Nenhuma regra',
    signedIn: true,
  },
  { name: 'calendar', path: '/agenda', ready: 'dezembro', signedIn: true },
  { name: 'notifications', path: '/notifications', ready: 'Report export fails', signedIn: true },
  { name: 'about', path: '/sobre', ready: 'Test entry', signedIn: true },
  { name: 'shortcuts', path: '/shortcuts', ready: 'Atalhos', signedIn: true },
  { name: 'trainings', path: '/treinamentos', ready: 'Treinamentos', signedIn: true },
  { name: 'profile', path: '/profile', ready: 'agent@example.test', signedIn: true },
]
