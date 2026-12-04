from __future__ import annotations

import json
import random
from contextlib import suppress
from datetime import datetime
from typing import Any

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import AdminUser, CurrentUser
from app.core.dependencies import DbSession
from app.models.ticket import Ticket
from app.schemas.checklist import ChecklistItemResponse, ChecklistProgress
from app.schemas.tag import TagResponse
from app.schemas.ticket import (
    AssigneeResponse,
    AssignTicketRequest,
    BulkUpdateTicketsRequest,
    MergeTicketRequest,
    OverrideSlaRequest,
    SearchMatchResponse,
    TicketDetailResponse,
    TicketEventResponse,
    TicketListResponse,
    TicketResponse,
    TicketTagsUpdateRequest,
    UpdatePriorityRequest,
    UpdateStatusRequest,
    UpdateTypeRequest,
)
from app.services.attachment_service import AttachmentService
from app.services.escalation_service import EscalationService
from app.services.outbox_service import enqueue_webhook
from app.services.ticket_search import TicketSearch
from app.services.ticket_search_match import describe_matches
from app.services.ticket_service import TicketService, TicketSort

router = APIRouter(prefix="/v1/tickets", tags=["tickets"])


def _assignee(ticket) -> AssigneeResponse | None:  # type: ignore[no-untyped-def]
    if ticket.assignee is None:
        return None
    return AssigneeResponse(id=ticket.assignee.id, name=ticket.assignee.name)


def _checklist_progress(ticket) -> ChecklistProgress:  # type: ignore[no-untyped-def]
    items = ticket.checklist_items or []
    return ChecklistProgress(done=sum(1 for i in items if i.is_done), total=len(items))


def _detail(ticket) -> TicketDetailResponse:  # type: ignore[no-untyped-def]
    return TicketDetailResponse(
        id=ticket.id,
        source_id=ticket.source_id,
        source_name=ticket.source.name if ticket.source else "",
        source_logo=ticket.source.logo if ticket.source else None,
        external_id=ticket.external_id,
        type=ticket.type,
        priority=ticket.priority,
        status=ticket.status,
        subject=ticket.subject,
        description=ticket.description,
        source_metadata=ticket.source_metadata,
        source_created_at=ticket.source_created_at,
        source_updated_at=ticket.source_updated_at,
        first_ingested_at=ticket.first_ingested_at,
        last_synced_at=ticket.last_synced_at,
        sla_due_at=ticket.sla_due_at,
        sla_started_at=ticket.sla_started_at,
        sla_paused_seconds=ticket.sla_paused_seconds or 0,
        sla_paused_since=ticket.sla_paused_since,
        first_response_due_at=ticket.first_response_due_at,
        first_response_at=ticket.first_response_at,
        resolved_at=ticket.resolved_at,
        assigned_to=_assignee(ticket),
        tags=[TagResponse.model_validate(t) for t in ticket.tags],
        merged_into_ticket_id=ticket.merged_into_ticket_id,
        alert_fingerprint=ticket.alert_fingerprint,
        occurrence_count=ticket.occurrence_count,
        last_occurrence_at=ticket.last_occurrence_at,
        previous_ticket_id=ticket.previous_ticket_id,
        merged_at=ticket.merged_at,
        csat_rating=ticket.csat_rating,
        csat_comment=ticket.csat_comment,
        csat_submitted_at=ticket.csat_submitted_at,
        csat_requested_at=ticket.csat_requested_at,
        deployment_scheduled_at=ticket.deployment_scheduled_at,
        pr_number=ticket.pr_number,
        checklist_progress=_checklist_progress(ticket),
        events=[TicketEventResponse.model_validate(e) for e in ticket.events],
        checklist_items=[
            ChecklistItemResponse.model_validate(i)
            for i in sorted(ticket.checklist_items, key=lambda i: i.position)
        ],
    )


def _list_item(
    t: Ticket, inbound_map: dict[int, datetime | None], match: Any = None
) -> TicketResponse:
    return TicketResponse(
        id=t.id,
        source_id=t.source_id,
        source_name=t.source.name if t.source else "",
        source_logo=t.source.logo if t.source else None,
        external_id=t.external_id,
        type=t.type,
        priority=t.priority,
        status=t.status,
        subject=t.subject,
        description=t.description,
        source_metadata=t.source_metadata,
        source_created_at=t.source_created_at,
        source_updated_at=t.source_updated_at,
        first_ingested_at=t.first_ingested_at,
        last_synced_at=t.last_synced_at,
        sla_due_at=t.sla_due_at,
        first_response_due_at=t.first_response_due_at,
        first_response_at=t.first_response_at,
        resolved_at=t.resolved_at,
        last_inbound_at=inbound_map.get(t.id),
        assigned_to=_assignee(t),
        tags=[TagResponse.model_validate(tag) for tag in t.tags],
        occurrence_count=t.occurrence_count,
        last_occurrence_at=t.last_occurrence_at,
        checklist_progress=_checklist_progress(t),
        search_match=SearchMatchResponse.model_validate(match) if match is not None else None,
    )


@router.get("", response_model=TicketListResponse)
async def list_tickets(
    db: DbSession,
    _: CurrentUser,
    source_id: int | None = Query(None),
    status: str | None = Query(None),
    priority: str | None = Query(None),
    type: str | None = Query(None),
    assigned_to_user_id: int | None = Query(None),
    unassigned: bool = Query(False),
    active_only: bool = Query(False),
    search: str | None = Query(None),
    created_after: datetime | None = Query(None),
    created_before: datetime | None = Query(None),
    resolved_after: datetime | None = Query(None),
    resolved_before: datetime | None = Query(None),
    tag_ids: list[int] | None = Query(None),
    ticket_ids: list[int] | None = Query(None),
    stalled: bool = Query(
        False,
        description="Only stalled tickets (GET /v1/escalation/stalled), stalled longest "
        "first; the other filters are ignored",
    ),
    sort: TicketSort = Query("default"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
) -> TicketListResponse:
    if stalled:
        return await _list_stalled(db, limit=limit, offset=offset)
    tickets, total, inbound_map = await TicketService(db).list_tickets(
        source_id=source_id,
        status=status,
        priority=priority,
        type=type,
        assigned_to_user_id=assigned_to_user_id,
        unassigned=unassigned,
        active_only=active_only,
        search=search,
        created_after=created_after,
        created_before=created_before,
        resolved_after=resolved_after,
        resolved_before=resolved_before,
        tag_ids=tag_ids,
        ticket_ids=ticket_ids,
        sort=sort,
        limit=limit,
        offset=offset,
    )
    ticket_search = TicketSearch.parse(search)
    matches = (
        await describe_matches(db, ticket_search, [t.id for t in tickets])
        if ticket_search is not None and ticket_ids is None
        else {}
    )

    items = [_list_item(t, inbound_map, matches.get(t.id)) for t in tickets]

    return TicketListResponse(items=items, total=total, limit=limit, offset=offset)


async def _list_stalled(db: AsyncSession, *, limit: int, offset: int) -> TicketListResponse:
    entries = await EscalationService(db).stalled()
    since = {entry.ticket.id: entry.since for entry in entries}
    tickets, _, inbound_map = await TicketService(db).list_tickets(
        ticket_ids=list(since), limit=max(len(since), 1)
    )
    tickets.sort(key=lambda t: since[t.id])
    page = tickets[offset : offset + limit]
    items = [
        _list_item(t, inbound_map).model_copy(update={"stalled_since": since[t.id]}) for t in page
    ]
    return TicketListResponse(items=items, total=len(tickets), limit=limit, offset=offset)


@router.get("/{ticket_id}", response_model=TicketDetailResponse)
async def get_ticket(ticket_id: int, db: DbSession, _: CurrentUser) -> TicketDetailResponse:
    ticket = await TicketService(db).get_ticket(ticket_id)
    if ticket is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ticket not found")

    return _detail(ticket)


@router.post("/internal", response_model=TicketDetailResponse, status_code=status.HTTP_201_CREATED)
async def create_internal_ticket(
    db: DbSession,
    current_user: CurrentUser,
    subject: str = Form(...),
    description: str = Form(...),
    type: str = Form(...),
    priority: str = Form(...),
    meta: str | None = Form(None),
    source_id: int | None = Form(None),
    assign_to_me: bool = Form(False),
    project: str | None = Form(None),
    files: list[UploadFile] = File(default=[]),
) -> TicketDetailResponse:
    meta_dict: dict[str, Any] | None = None
    if meta:
        with suppress(ValueError):
            meta_dict = json.loads(meta)

    ticket = await TicketService(db).create_internal_ticket(
        subject=subject,
        description=description,
        type=type,
        priority=priority,
        user_id=current_user.id,
        user_name=current_user.name,
        meta=meta_dict,
        source_id=source_id,
        assign_to_me=assign_to_me,
        tag_names=[project] if project else None,
    )

    att_service = AttachmentService(db)
    for file in files:
        if file.filename:
            with suppress(ValueError):
                await att_service.upload(ticket.id, file, current_user.id)

    return _detail(ticket)


@router.patch("/{ticket_id}/status", response_model=TicketDetailResponse)
async def update_ticket_status(
    ticket_id: int,
    body: UpdateStatusRequest,
    db: DbSession,
    current_user: CurrentUser,
) -> TicketDetailResponse:
    ticket, error = await TicketService(db).update_ticket_status(
        ticket_id,
        body.status,
        changed_by_user_id=current_user.id,
        comment=body.comment,
        deployment_scheduled_at=body.deployment_scheduled_at,
        pr_number=body.pr_number,
        changed_by_name=current_user.name,
    )
    if error == "not_found":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ticket not found")
    if error:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=error)
    assert ticket is not None

    # The status change itself is queued for ticket.source's webhook by
    # ticket_sync_hooks, in the same transaction — see Aegis #1436/#1437, ADR-014.

    # CSAT request: send when ticket is resolved/closed and source has CSAT enabled
    _CSAT_TRIGGER_STATUSES = {"resolved", "closed"}
    if (
        body.status in _CSAT_TRIGGER_STATUSES
        and ticket.source
        and ticket.source.webhook_url
        and ticket.source.csat_enabled
        and ticket.csat_submitted_at is None  # don't re-request if already rated
        and random.randint(1, 100) <= ticket.source.csat_sampling_pct
    ):
        from datetime import UTC

        ticket.csat_requested_at = datetime.now(UTC)
        enqueue_webhook(
            db,
            ticket,
            "csat_request",
            {"external_id": ticket.external_id, "ticket_id": ticket.id},
        )
        await db.commit()

    return _detail(ticket)


@router.patch("/{ticket_id}/assign", response_model=TicketDetailResponse)
async def assign_ticket(
    ticket_id: int,
    body: AssignTicketRequest,
    db: DbSession,
    current_user: CurrentUser,
) -> TicketDetailResponse:
    ticket = await TicketService(db).assign_ticket(
        ticket_id,
        body.user_id,
        assigned_by_name=current_user.name,
        assigned_by_user_id=current_user.id,
    )
    if ticket is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ticket not found")

    agent_name = ticket.assignee.name if ticket.assignee else current_user.name
    if enqueue_webhook(
        db,
        ticket,
        "assigned",
        {"external_id": ticket.external_id, "assigned_to_name": agent_name},
    ):
        await db.commit()

    return _detail(ticket)


@router.patch("/{ticket_id}/sla", response_model=TicketDetailResponse)
async def override_sla(
    ticket_id: int,
    body: OverrideSlaRequest,
    db: DbSession,
    admin: AdminUser,
) -> TicketDetailResponse:
    """Override the SLA deadline for a ticket. Restricted to admin."""
    svc = TicketService(db)
    ticket = await svc.get_ticket(ticket_id)
    if ticket is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ticket not found")

    from app.models.ticket_event import TicketEvent
    from app.services.sla_service import SlaService

    old_priority = ticket.priority
    sla_svc = SlaService(db)
    await sla_svc.override_due_at(ticket, body.due_at, changed_by=admin.name, reason=body.reason)

    new_priority = await sla_svc.infer_priority_for_deadline(body.due_at)

    events: list[TicketEvent] = [
        TicketEvent(
            ticket_id=ticket_id,
            event_type="sla_overridden",
            payload={
                "new_due_at": body.due_at.isoformat(),
                **({"reason": body.reason} if body.reason else {}),
            },
        )
    ]

    if new_priority and new_priority != old_priority:
        ticket.priority = new_priority
        events.append(
            TicketEvent(
                ticket_id=ticket_id,
                event_type="priority_changed",
                payload={
                    "old_priority": old_priority,
                    "new_priority": new_priority,
                    "changed_by": admin.name,
                    "reason": "SLA override",
                },
            )
        )

    for event in events:
        db.add(event)
    enqueue_webhook(
        db,
        ticket,
        "deadline_updated",
        {
            "external_id": ticket.external_id,
            "sla_due_at": body.due_at.isoformat(),
            "changed_by": admin.name,
            **({"reason": body.reason} if body.reason else {}),
        },
    )
    await db.commit()

    ticket = await svc.get_ticket(ticket_id)
    return _detail(ticket)


@router.put("/{ticket_id}/tags", response_model=TicketDetailResponse)
async def update_ticket_tags(
    ticket_id: int,
    body: TicketTagsUpdateRequest,
    db: DbSession,
    current_user: CurrentUser,
) -> TicketDetailResponse:
    """Update tags for a ticket."""
    ticket = await TicketService(db).update_tags(
        ticket_id=ticket_id, tag_ids=body.tag_ids, changed_by=current_user.name
    )
    if ticket is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ticket not found")

    return _detail(ticket)


_VALID_PRIORITIES = {"low", "medium", "high", "urgent"}


@router.patch("/{ticket_id}/priority", response_model=TicketDetailResponse)
async def update_ticket_priority(
    ticket_id: int,
    body: UpdatePriorityRequest,
    db: DbSession,
    current_user: CurrentUser,
) -> TicketDetailResponse:
    """Override the priority of a ticket."""
    if body.priority not in _VALID_PRIORITIES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Invalid priority. Must be one of: {', '.join(sorted(_VALID_PRIORITIES))}",
        )

    from app.models.ticket_event import TicketEvent

    svc = TicketService(db)
    ticket = await svc.get_ticket(ticket_id)
    if ticket is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ticket not found")

    old_priority = ticket.priority
    ticket.priority = body.priority
    db.add(
        TicketEvent(
            ticket_id=ticket_id,
            event_type="priority_changed",
            payload={
                "old_priority": old_priority,
                "new_priority": body.priority,
                "changed_by": current_user.name,
            },
        )
    )
    await db.commit()

    ticket = await svc.get_ticket(ticket_id)
    return _detail(ticket)


_VALID_TYPES = {"bug", "improvement", "question", "support"}


@router.patch("/{ticket_id}/type", response_model=TicketDetailResponse)
async def update_ticket_type(
    ticket_id: int,
    body: UpdateTypeRequest,
    db: DbSession,
    admin: AdminUser,
) -> TicketDetailResponse:
    """Override the type of a ticket. Admin-only — unlike priority, type drives the GF
    quality-review workflow (see ADR-003), so changing it needs to be a deliberate call."""
    if body.type not in _VALID_TYPES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Invalid type. Must be one of: {', '.join(sorted(_VALID_TYPES))}",
        )

    from app.models.ticket_event import TicketEvent

    svc = TicketService(db)
    ticket = await svc.get_ticket(ticket_id)
    if ticket is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ticket not found")

    old_type = ticket.type
    ticket.type = body.type
    db.add(
        TicketEvent(
            ticket_id=ticket_id,
            event_type="type_changed",
            payload={
                "old_type": old_type,
                "new_type": body.type,
                "changed_by": admin.name,
            },
        )
    )
    await db.commit()

    ticket = await svc.get_ticket(ticket_id)
    return _detail(ticket)


@router.post("/bulk-update", response_model=list[TicketResponse])
async def bulk_update_tickets(
    body: BulkUpdateTicketsRequest,
    db: DbSession,
    current_user: CurrentUser,
) -> list[TicketResponse]:
    """Update multiple tickets at once."""
    if body.priority and body.priority not in _VALID_PRIORITIES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Invalid priority: {body.priority}",
        )

    svc = TicketService(db)
    updated_tickets = await svc.bulk_update(
        ticket_ids=body.ticket_ids,
        status=body.status,
        priority=body.priority,
        assigned_to_user_id=body.assigned_to_user_id,
        changed_by_user_name=current_user.name,
        comment=body.comment,
    )

    # Status changes are queued by ticket_sync_hooks — see Aegis #1436/#1437. It also
    # fixes this route previously sending event_type "status_updated" instead of
    # "status_changed", which the GF-side webhook receiver never recognized
    # (AegisWebhookController only matches "status_changed").
    queued = False
    for ticket in updated_tickets:
        if body.priority:
            queued |= enqueue_webhook(
                db,
                ticket,
                "priority_updated",
                {
                    "external_id": ticket.external_id,
                    "priority": body.priority,
                    "changed_by": current_user.name,
                },
            )
        if body.assigned_to_user_id is not None:
            agent_name = ticket.assignee.name if ticket.assignee else "Unassigned"
            queued |= enqueue_webhook(
                db,
                ticket,
                "assigned",
                {"external_id": ticket.external_id, "assigned_to_name": agent_name},
            )
    if queued:
        await db.commit()

    return [
        TicketResponse(
            id=t.id,
            source_id=t.source_id,
            source_name=t.source.name if t.source else "",
            source_logo=t.source.logo if t.source else None,
            external_id=t.external_id,
            type=t.type,
            priority=t.priority,
            status=t.status,
            subject=t.subject,
            description=t.description,
            source_metadata=t.source_metadata,
            source_created_at=t.source_created_at,
            source_updated_at=t.source_updated_at,
            first_ingested_at=t.first_ingested_at,
            last_synced_at=t.last_synced_at,
            sla_due_at=t.sla_due_at,
            sla_started_at=t.sla_started_at,
            sla_paused_seconds=t.sla_paused_seconds or 0,
            sla_paused_since=t.sla_paused_since,
            first_response_due_at=t.first_response_due_at,
            first_response_at=t.first_response_at,
            assigned_to=_assignee(t),
            tags=[TagResponse.model_validate(tag) for tag in (t.tags or [])],
            merged_into_ticket_id=t.merged_into_ticket_id,
            alert_fingerprint=t.alert_fingerprint,
            occurrence_count=t.occurrence_count,
            last_occurrence_at=t.last_occurrence_at,
            previous_ticket_id=t.previous_ticket_id,
            merged_at=t.merged_at,
            csat_rating=t.csat_rating,
            csat_comment=t.csat_comment,
            csat_submitted_at=t.csat_submitted_at,
            csat_requested_at=t.csat_requested_at,
            deployment_scheduled_at=t.deployment_scheduled_at,
            pr_number=t.pr_number,
            checklist_progress=_checklist_progress(t),
        )
        for t in updated_tickets
    ]


@router.post("/{ticket_id}/merge", response_model=TicketDetailResponse)
async def merge_ticket(
    ticket_id: int,
    body: MergeTicketRequest,
    db: DbSession,
    current_user: CurrentUser,
) -> TicketDetailResponse:
    """Merge ticket_id (duplicate/secondary) into body.target_ticket_id (primary).
    All messages are moved to the target. Source becomes status='merged'. Irreversible.
    """
    ticket, error = await TicketService(db).merge_ticket(
        source_ticket_id=ticket_id,
        target_ticket_id=body.target_ticket_id,
        merged_by_name=current_user.name,
    )
    if error == "cannot_merge_into_self":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Um ticket não pode ser mesclado nele mesmo.",
        )
    if error in ("source_not_found", "target_not_found"):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ticket não encontrado.")
    if error == "source_already_merged":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Este ticket já foi mesclado em outro.",
        )
    if error == "target_already_merged":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="O ticket de destino já foi mesclado — escolha o ticket principal.",
        )
    if ticket is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Merge failed."
        )

    return _detail(ticket)
