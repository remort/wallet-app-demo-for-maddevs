from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import StripeWebhookEvent


class WebhookEventRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def insert_if_new(
        self,
        event_id: str,
        event_type: str,
        payment_id: str | None,
        payload: dict,
    ) -> bool:
        stmt = (
            insert(StripeWebhookEvent)
            .values(
                event_id=event_id,
                event_type=event_type,
                payment_id=payment_id,
                payload=payload,
            )
            .on_conflict_do_nothing(index_elements=["event_id"])
            .returning(StripeWebhookEvent.id)
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none() is not None
