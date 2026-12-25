from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Payment


class PaymentRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    @staticmethod
    def _prepare(stmt, for_update: bool):
        if for_update:
            stmt = stmt.with_for_update()
        return stmt.execution_options(populate_existing=True)

    async def create_idempotent(
        self,
        *,
        payment_id: str,
        customer_id: str,
        idempotency_key: str,
        values: dict,
    ) -> tuple[Payment, bool]:
        stmt = (
            insert(Payment)
            .values(
                payment_id=payment_id,
                customer_id=customer_id,
                idempotency_key=idempotency_key,
                **values,
            )
            .on_conflict_do_nothing(constraint="uq_payments_customer_idempotency")
            .returning(Payment.id)
        )
        inserted_id = (await self.session.execute(stmt)).scalar_one_or_none()
        payment = await self.get_by_idempotency_key(customer_id, idempotency_key)
        if payment is None:
            raise RuntimeError("Payment was not created or found")
        return payment, inserted_id is not None

    async def get_by_id(
        self,
        payment_id: str,
        customer_id: str | None = None,
        *,
        for_update: bool = False,
    ) -> Payment | None:
        stmt = select(Payment).where(Payment.payment_id == payment_id)
        if customer_id is not None:
            stmt = stmt.where(Payment.customer_id == customer_id)
        result = await self.session.execute(self._prepare(stmt, for_update))
        return result.scalar_one_or_none()

    async def get_by_db_id(
        self, db_id: int, *, for_update: bool = False
    ) -> Payment | None:
        stmt = select(Payment).where(Payment.id == db_id)
        result = await self.session.execute(self._prepare(stmt, for_update))
        return result.scalar_one_or_none()

    async def get_by_intent_id(
        self, intent_id: str, *, for_update: bool = False
    ) -> Payment | None:
        stmt = select(Payment).where(Payment.stripe_payment_intent_id == intent_id)
        result = await self.session.execute(self._prepare(stmt, for_update))
        return result.scalar_one_or_none()

    async def get_by_idempotency_key(
        self, customer_id: str, key: str
    ) -> Payment | None:
        stmt = select(Payment).where(
            Payment.customer_id == customer_id,
            Payment.idempotency_key == key,
        )
        result = await self.session.execute(self._prepare(stmt, False))
        return result.scalar_one_or_none()

    async def list_by_customer(
        self, customer_id: str, limit: int = 50, offset: int = 0
    ) -> list[Payment]:
        result = await self.session.execute(
            select(Payment)
            .where(Payment.customer_id == customer_id)
            .order_by(Payment.id.desc())
            .limit(limit)
            .offset(offset)
        )
        return list(result.scalars().all())
