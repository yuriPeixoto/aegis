export type TicketType = 'BUG' | 'IMPROVEMENT' | 'QUESTION' | 'SUPPORT'
export type TicketPriority = 'URGENT' | 'HIGH' | 'MEDIUM' | 'LOW'
export type TicketStatus =
  | 'OPEN'
  | 'IN_PROGRESS'
  | 'WAITING_DEV'
  | 'IN_DEV'
  | 'PENDING_CLOSURE'
  | 'RESOLVED'
  | 'CLOSED'
  | 'CANCELLED'
  | 'MERGED'

export interface TicketEvent {
  id: number
  event_type: string
  payload: Record<string, unknown> | null
  occurred_at: string
}

export interface Assignee {
  id: number
  name: string
}

export interface Tag {
  id: number
  name: string
  color: string
  description: string | null
}

export interface ChecklistItem {
  id: number
  text: string
  is_done: boolean
  position: number
  created_by: number | null
  done_by: number | null
  done_at: string | null
  created_at: string
}

export interface ChecklistProgress {
  done: number
  total: number
}

export interface SnippetSegment {
  text: string
  match: boolean
}

export type SearchMatchField = 'subject' | 'description' | 'message' | 'internal_note' | 'reference'

export interface SearchMatch {
  field: SearchMatchField
  // Highlighted subject when field is 'subject'; an excerpt for description and messages.
  snippet: SnippetSegment[]
}

export type TicketSort = 'default' | 'relevance'

export interface Ticket {
  id: number
  source_id: number
  source_name: string
  source_logo: string | null
  external_id: string
  type: string | null
  priority: string | null
  status: string
  subject: string
  description: string | null
  source_metadata: Record<string, unknown> | null
  source_created_at: string | null
  source_updated_at: string | null
  first_ingested_at: string
  last_synced_at: string
  sla_due_at: string | null
  sla_started_at: string | null
  sla_paused_since: string | null
  sla_status: 'on_time' | 'at_risk' | 'overdue' | 'met' | 'paused' | null
  last_inbound_at: string | null
  assigned_to: Assignee | null
  tags: Tag[]
  merged_into_ticket_id: number | null
  merged_at: string | null
  occurrence_count: number
  last_occurrence_at: string | null
  previous_ticket_id?: number | null
  deployment_scheduled_at: string | null
  pr_number: string | null
  checklist_progress: ChecklistProgress | null
  // Only in a list with a search term: where the term was found in this ticket.
  search_match?: SearchMatch | null
  first_response_due_at?: string | null
  first_response_at?: string | null
  // Only in the stalled list (?stalled=1): since when escalation sees it stalled.
  stalled_since?: string | null
}

export interface TicketDetail extends Ticket {
  events: TicketEvent[]
  checklist_items: ChecklistItem[]
}

export interface TicketListResponse {
  items: Ticket[]
  total: number
  limit: number
  offset: number
}

export interface TicketMessage {
  id: number
  direction: 'inbound' | 'outbound'
  author_name: string
  author_user_id: number | null
  body: string
  is_internal: boolean
  mentioned_user_ids: number[]
  created_at: string
  attachments?: {
    id: number
    filename: string
    content_type: string
    size_bytes: number
    download_url: string
    is_internal: boolean
  }[]
}

export interface TicketAttachment {
  id: number
  ticket_id: number
  original_filename: string
  content_type: string
  size_bytes: number
  is_internal: boolean
  created_at: string
  download_url: string
}

export interface NoteAuthor {
  id: number
  name: string
}

export interface Note {
  id: number
  ticket_id: number
  body: string
  author: NoteAuthor | null
  created_at: string
}

export interface TicketFilters {
  source_id?: number
  status?: string
  active_only?: boolean
  priority?: string
  type?: string
  search?: string
  assigned_to_user_id?: number
  unassigned?: boolean
  tag_ids?: number[]
  ticket_ids?: number[]
  // Only the tickets escalation already warned about and that are still stalled;
  // the API ignores the other filters then.
  stalled?: boolean
  // 'relevance' only changes the order while there is a search term.
  sort?: TicketSort
  limit?: number
  offset?: number
}
