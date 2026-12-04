from __future__ import annotations

from fastapi import APIRouter, HTTPException, status

from app.core.auth import AdminUser, CurrentUser
from app.core.dependencies import DbSession
from app.routers.messages import MessageResponse, _to_response
from app.schemas.canned_response import (
    ApplyCannedResponseRequest,
    CannedResponseCreate,
    CannedResponseResponse,
    CannedResponseUpdate,
)
from app.services.canned_response_service import CannedResponseService
from app.services.message_service import MessageService
from app.services.outbox_service import enqueue_webhook
from app.services.ticket_service import TicketService

router = APIRouter(prefix="/v1/canned-responses", tags=["canned-responses"])


@router.get("", response_model=list[CannedResponseResponse])
async def list_canned_responses(db: DbSession, _user: CurrentUser) -> list[CannedResponseResponse]:
    responses = await CannedResponseService(db).list_responses()
    return [CannedResponseResponse.model_validate(r) for r in responses]


@router.post(
    "",
    response_model=CannedResponseResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_canned_response(
    body: CannedResponseCreate,
    db: DbSession,
    user: CurrentUser,
) -> CannedResponseResponse:
    response = await CannedResponseService(db).create_response(body, user.id)
    return CannedResponseResponse.model_validate(response)


@router.get("/{response_id}", response_model=CannedResponseResponse)
async def get_canned_response(
    response_id: int, db: DbSession, _user: CurrentUser
) -> CannedResponseResponse:
    response = await CannedResponseService(db).get_response(response_id)
    if not response:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Canned response not found"
        )
    return CannedResponseResponse.model_validate(response)


@router.patch("/{response_id}", response_model=CannedResponseResponse)
async def update_canned_response(
    response_id: int,
    body: CannedResponseUpdate,
    db: DbSession,
    _user: CurrentUser,  # Any agent can update for now, or restrict to AdminUser
) -> CannedResponseResponse:
    response = await CannedResponseService(db).update_response(response_id, body)
    if not response:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Canned response not found"
        )
    return CannedResponseResponse.model_validate(response)


@router.delete("/{response_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_canned_response(response_id: int, db: DbSession, _user: AdminUser) -> None:
    success = await CannedResponseService(db).delete_response(response_id)
    if not success:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Canned response not found"
        )


@router.post("/apply", response_model=MessageResponse)
async def apply_canned_response(
    body: ApplyCannedResponseRequest,
    db: DbSession,
    current_user: CurrentUser,
) -> MessageResponse:
    svc = CannedResponseService(db)
    ticket_svc = TicketService(db)
    msg_svc = MessageService(db)

    canned = await svc.get_response(body.canned_response_id)
    if not canned:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Canned response not found"
        )

    ticket = await ticket_svc.get_ticket(body.ticket_id)
    if not ticket:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ticket not found")

    # 1. Substitute variables in body
    final_body = svc.substitute_variables(canned.body, ticket, current_user)

    # 2. Apply actions if present
    if canned.actions:
        actions = canned.actions
        # We use bulk_update logic for simplicity even for a single ticket
        await ticket_svc.bulk_update(
            [ticket.id],
            status=actions.get("status"),
            priority=actions.get("priority"),
            assigned_to_user_id=actions.get("assigned_to_user_id"),
            changed_by_user_name=current_user.name,
            comment=f"Applied canned response: {canned.title}",
        )
        # Reload ticket to get the updated state
        ticket = await ticket_svc.get_ticket(ticket.id)
        assert ticket is not None

        # The status change, if any, is queued by ticket_sync_hooks. This route
        # used to send its own status_changed as well (a duplicate, and without
        # status_for_source).

    # 3. Send the message (reply)
    message = await msg_svc.create_outbound(
        ticket, final_body, current_user.name, author_user_id=current_user.id
    )

    # 4. Queue the reply for the source's webhook
    if enqueue_webhook(
        db,
        ticket,
        "agent_reply",
        {
            "external_id": ticket.external_id,
            "body": final_body,
            "agent_name": current_user.name,
            "attachment_ids": [],
        },
    ):
        await db.commit()

    # Reload message with attachments (if any, though apply-canned doesn't support them yet)
    message = await msg_svc.get_with_attachments(message.id)
    return _to_response(message)
