from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Order


class OrderRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def create(self, order: Order) -> Order:
        self.session.add(order)
        await self.session.flush()
        return order

    async def lock(
        self, order_id: str, customer_id: str | None = None
    ) -> Order | None:
        stmt = select(Order).where(Order.order_id == order_id)
        if customer_id is not None:
            stmt = stmt.where(Order.customer_id == customer_id)
        result = await self.session.execute(
            stmt.with_for_update().execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def get(
        self, order_id: str, customer_id: str | None = None
    ) -> Order | None:
        stmt = select(Order).where(Order.order_id == order_id)
        if customer_id is not None:
            stmt = stmt.where(Order.customer_id == customer_id)
        result = await self.session.execute(
            stmt.execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def list_by_customer(
        self, customer_id: str, limit: int = 50, offset: int = 0
    ) -> list[Order]:
        result = await self.session.execute(
            select(Order)
            .where(Order.customer_id == customer_id)
            .order_by(Order.id.desc())
            .limit(limit)
            .offset(offset)
        )
        return list(result.scalars().all())
