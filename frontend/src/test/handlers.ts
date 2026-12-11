import { http, HttpResponse } from 'msw'
import {
  aboutInfo,
  makeTicket,
  makeTicketDetail,
  makeTicketList,
  makeUser,
  source,
} from './fixtures'

// What a signed-in agent's screens ask for. Tests override single routes with server.use().
export const defaultHandlers = [
  http.post('/v1/auth/login', () =>
    HttpResponse.json({ access_token: 'test-token', must_change_password: false }),
  ),
  http.get('/v1/auth/me', () => HttpResponse.json(makeUser())),
  http.get('/v1/about', () => HttpResponse.json(aboutInfo)),
  http.get('/v1/views', () => HttpResponse.json([])),
  http.get('/v1/sources', () => HttpResponse.json([source])),
  http.get('/v1/tags', () => HttpResponse.json([])),
  http.get('/v1/users', () => HttpResponse.json([makeUser()])),
  http.get('/v1/canned-responses', () => HttpResponse.json([])),
  http.get('/v1/me/notifications', () => HttpResponse.json([])),
  http.get('/v1/me/notifications/unread-count', () => HttpResponse.json({ count: 0 })),
  http.get('/v1/tickets', () => HttpResponse.json(makeTicketList([makeTicket()]))),
  http.get('/v1/tickets/:id', ({ params }) =>
    HttpResponse.json(makeTicketDetail({ id: Number(params.id) })),
  ),
  http.get('/v1/tickets/:id/messages', () => HttpResponse.json([])),
  http.get('/v1/tickets/:id/attachments', () => HttpResponse.json([])),
  http.get('/v1/tickets/:id/notes', () => HttpResponse.json([])),
  http.post('/v1/me/notifications/read-ticket/:id', () => new HttpResponse(null, { status: 204 })),
  http.patch('/v1/me/notifications/:id/read', () => new HttpResponse(null, { status: 204 })),
  http.post('/v1/me/notifications/read-all', () => new HttpResponse(null, { status: 204 })),
]
