from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, computed_field

from .checklist import ChecklistItemResponse, ChecklistProgress
from .tag import TagResponse

_TERMINAL_STATUSES = {"resolved", "closed", "cancelled"}


class TicketEventResponse(BaseModel):
    id: int
    event_type: str
    payload: dict[str, Any] | None
    occurred_at: datetime

    model_config = {"from_attributes": True}


class AssigneeResponse(BaseModel):
    id: int
    name: str

    model_config = {"from_attributes": True}


class SnippetSegmentResponse(BaseModel):
    text: str
    match: bool

    model_config = {"from_attributes": True}


class SearchMatchResponse(BaseModel):
    """Where the search term was found. ``snippet`` is the highlighted subject when
    ``field`` is "subject", an excerpt for description and messages, empty for a
    reference."""

    field: Literal["subject", "description", "message", "internal_note", "reference"]
    snippet: list[SnippetSegmentResponse]

    model_config = {"from_attributes": True}


class TicketResponse(BaseModel):
    id: int
    source_id: int
    source_name: str
    source_logo: str | None = None
    external_id: str
    type: str | None
    priority: str | None
    status: str
    subject: str
    description: str | None
    source_metadata: dict[str, Any] | None
    source_created_at: datetime | None
    source_updated_at: datetime | None
    first_ingested_at: datetime
    last_synced_at: datetime
    sla_due_at: datetime | None = None
    sla_started_at: datetime | None = None
    sla_paused_seconds: int = 0
    sla_paused_since: datetime | None = None
    first_response_due_at: datetime | None = None
    first_response_at: datetime | None = None
    # Only in a list with stalled=true: since when an escalation rule sees it stalled
    stalled_since: datetime | None = None
    resolved_at: datetime | None = None
    last_inbound_at: datetime | None = None
    assigned_to: AssigneeResponse | None = None
    tags: list[TagResponse] = []
    merged_into_ticket_id: int | None = None
    merged_at: datetime | None = None
    alert_fingerprint: str | None = None
    occurrence_count: int = 1
    last_occurrence_at: datetime | None = None
    previous_ticket_id: int | None = None
    csat_rating: int | None = None
    csat_comment: str | None = None
    csat_submitted_at: datetime | None = None
    csat_requested_at: datetime | None = None
    deployment_scheduled_at: datetime | None = None
    pr_number: str | None = None
    checklist_progress: ChecklistProgress | None = None
    # Only in a list with a search term: where it was found in this ticket.
    search_match: SearchMatchResponse | None = None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def sla_status(self) -> str | None:
        if self.sla_due_at is None:
            return None
        if self.sla_paused_since is not None:
            return "paused"
        if self.status in _TERMINAL_STATUSES:
            return "met"
        now = datetime.now(UTC)
        if now >= self.sla_due_at:
            return "overdue"
        # Use sla_started_at for the total span if available, else fall back to ingestion
        reference = self.sla_started_at or self.first_ingested_at
        total = (self.sla_due_at - reference).total_seconds()
        remaining = (self.sla_due_at - now).total_seconds()
        if total > 0 and remaining / total < 0.2:
            return "at_risk"
        return "on_time"

    model_config = {"from_attributes": True}


class AssignTicketRequest(BaseModel):
    user_id: int | None


class UpdateStatusRequest(BaseModel):
    status: str
    comment: str | None = None
    deployment_scheduled_at: datetime | None = None
    pr_number: str | None = None


class OverrideSlaRequest(BaseModel):
    due_at: datetime
    reason: str | None = None


class UpdatePriorityRequest(BaseModel):
    priority: str


class UpdateTypeRequest(BaseModel):
    type: str


class InternalTicketCreate(BaseModel):
    subject: str
    description: str
    type: str  # Bug / Melhoria / Sugestão
    priority: str
    meta: dict[str, Any] | None = None


class BulkUpdateTicketsRequest(BaseModel):
    ticket_ids: list[int]
    status: str | None = None
    priority: str | None = None
    assigned_to_user_id: int | None = None
    comment: str | None = None


class TicketTagsUpdateRequest(BaseModel):
    tag_ids: list[int]


class MergeTicketRequest(BaseModel):
    target_ticket_id: int


class TicketDetailResponse(TicketResponse):
    events: list[TicketEventResponse]
    checklist_items: list[ChecklistItemResponse] = []


class TicketListResponse(BaseModel):
    items: list[TicketResponse]
    total: int
    limit: int
    offset: int
