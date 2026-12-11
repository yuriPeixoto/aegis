// Data shaped like the API responses (as /v1 returns them), for tests only.
import type { User } from '../hooks/useAuth'
import type { AppNotification } from '../hooks/useNotifications'
import type { Ticket, TicketDetail, TicketListResponse, TicketMessage } from '../types/ticket'

export const APP_VERSION = '1.11.0'
const CREATED_AT = '2026-12-01T12:00:00Z'

export function makeUser(overrides: Partial<User> = {}): User {
  return {
    id: 1,
    email: 'agent@example.test',
    name: 'Ana Agent',
    role: 'admin',
    is_active: true,
    is_senior: false,
    must_change_password: false,
    avatar: null,
    // Already seen: keeps the "what's new" modal closed
    last_seen_version: APP_VERSION,
    created_at: CREATED_AT,
    ...overrides,
  }
}

export function makeTicket(overrides: Partial<Ticket> = {}): Ticket {
  return {
    id: 42,
    source_id: 1,
    source_name: 'Fleet System',
    source_logo: null,
    external_id: 'SUP-2026-0042',
    type: 'bug',
    priority: 'high',
    status: 'open',
    subject: 'Report export fails',
    description: 'The monthly report export returns an error.',
    source_metadata: null,
    source_created_at: CREATED_AT,
    source_updated_at: CREATED_AT,
    first_ingested_at: CREATED_AT,
    last_synced_at: CREATED_AT,
    sla_due_at: null,
    sla_started_at: null,
    sla_paused_since: null,
    sla_status: null,
    last_inbound_at: null,
    assigned_to: null,
    tags: [],
    merged_into_ticket_id: null,
    merged_at: null,
    occurrence_count: 1,
    last_occurrence_at: null,
    previous_ticket_id: null,
    deployment_scheduled_at: null,
    pr_number: null,
    checklist_progress: { done: 0, total: 0 },
    search_match: null,
    first_response_due_at: null,
    first_response_at: null,
    stalled_since: null,
    ...overrides,
  }
}

export function makeTicketDetail(overrides: Partial<TicketDetail> = {}): TicketDetail {
  return { ...makeTicket(), events: [], checklist_items: [], ...overrides }
}

export function makeTicketList(items: Ticket[]): TicketListResponse {
  return { items, total: items.length, limit: 20, offset: 0 }
}

export function makeMessage(overrides: Partial<TicketMessage> = {}): TicketMessage {
  return {
    id: 1,
    direction: 'inbound',
    author_name: 'Customer',
    author_user_id: null,
    body: 'Any news on this?',
    is_internal: false,
    mentioned_user_ids: [],
    created_at: CREATED_AT,
    attachments: [],
    ...overrides,
  }
}

export function makeNotification(overrides: Partial<AppNotification> = {}): AppNotification {
  return {
    id: 1,
    type: 'assigned',
    ticket_id: 42,
    ticket_external_id: 'SUP-2026-0042',
    ticket_subject: 'Report export fails',
    actor_name: 'Bruno Lead',
    event_date: null,
    read_at: null,
    created_at: CREATED_AT,
    source_id: 1,
    source_name: 'Fleet System',
    payload: null,
    ...overrides,
  }
}

export const aboutInfo = {
  version: APP_VERSION,
  build_date: '2026-12-11',
  env: 'test',
  github_url: 'https://github.com/example/aegis',
  changelog: [{ version: APP_VERSION, date: '2026-12-11', highlights: ['Test entry'] }],
}

export const source = {
  id: 1,
  name: 'Fleet System',
  slug: 'fleet',
  is_active: true,
  logo: null,
  webhook_url: null,
  webhook_url_internal: null,
  csat_enabled: false,
  csat_sampling_pct: 100,
  kind: 'system',
  alert_tag_id: null,
  alert_recipient_user_id: null,
  rate_limit_per_minute: null,
  created_at: CREATED_AT,
}
