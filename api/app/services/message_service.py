from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.ticket import Ticket
from app.models.ticket_message import TicketMessage
from app.services.sla_service import SlaService


class MessageService:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def list_messages(self, ticket_id: int) -> list[TicketMessage]:
        result = await self._db.execute(
            select(TicketMessage)
            .where(TicketMessage.ticket_id == ticket_id)
            .options(selectinload(TicketMessage.attachments))
            .order_by(TicketMessage.created_at.asc())
        )
        return list(result.scalars().all())

    async def get_with_attachments(self, message_id: int) -> TicketMessage:
        result = await self._db.execute(
            select(TicketMessage)
            .where(TicketMessage.id == message_id)
            .options(selectinload(TicketMessage.attachments))
            # expire_on_commit=False: without this the identity map hands back the
            # message loaded before the upload, with its attachments still empty
            .execution_options(populate_existing=True)
        )
        return result.scalar_one()

    async def create_outbound(
        self,
        ticket: Ticket,
        body: str,
        agent_name: str,
        is_internal: bool = False,
        author_user_id: int | None = None,
        mentioned_user_ids: list[int] | None = None,
    ) -> TicketMessage:
        now = datetime.now(UTC)
        message = TicketMessage(
            ticket_id=ticket.id,
            direction="outbound",
            author_name=agent_name,
            body=body,
            is_internal=is_internal,
            author_user_id=author_user_id,
            mentioned_user_ids=mentioned_user_ids or [],
            created_at=now,
        )
        self._db.add(message)
        # An agent's public reply (automatic messages have no author_user_id)
        if not is_internal and author_user_id is not None:
            await SlaService(self._db).record_first_response(ticket, now)
        await self._db.commit()

        result = await self._db.execute(
            select(TicketMessage)
            .where(TicketMessage.id == message.id)
            .options(selectinload(TicketMessage.attachments))
        )
        return result.scalar_one()

    async def create_inbound(
        self,
        ticket: Ticket,
        body: str,
        author_name: str,
        source_message_id: str | None = None,
    ) -> TicketMessage | None:
        """Create an inbound message. Returns None if source_message_id already exists (dedup)."""
        if source_message_id:
            result = await self._db.execute(
                select(TicketMessage).where(
                    TicketMessage.ticket_id == ticket.id,
                    TicketMessage.source_message_id == source_message_id,
                )
            )
            if result.scalar_one_or_none() is not None:
                return None  # duplicate

        message = TicketMessage(
            ticket_id=ticket.id,
            direction="inbound",
            author_name=author_name,
            body=body,
            source_message_id=source_message_id,
        )
        self._db.add(message)
        await self._db.commit()
        await self._db.refresh(message)
        return message
