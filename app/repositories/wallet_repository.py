from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Wallet, WalletTransaction


class WalletRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def get(self, customer_id: str, currency: str) -> Wallet | None:
        result = await self.session.execute(
            select(Wallet)
            .where(Wallet.customer_id == customer_id, Wallet.currency == currency)
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def get_or_create_for_update(self, customer_id: str, currency: str) -> Wallet:
        await self.session.execute(
            insert(Wallet)
            .values(customer_id=customer_id, currency=currency, balance=Decimal("0"))
            .on_conflict_do_nothing(constraint="uq_wallets_customer_currency")
        )
        result = await self.session.execute(
            select(Wallet)
            .where(Wallet.customer_id == customer_id, Wallet.currency == currency)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return result.scalar_one()

    async def add_transaction(
        self,
        wallet_id: int,
        kind,
        amount: Decimal,
        balance_after: Decimal,
        reference_id: str,
        description: str | None = None,
    ) -> WalletTransaction:
        transaction = WalletTransaction(
            wallet_id=wallet_id,
            kind=kind,
            amount=amount,
            balance_after=balance_after,
            reference_id=reference_id,
            description=description,
        )
        self.session.add(transaction)
        await self.session.flush()
        return transaction

    async def list_transactions(
        self,
        customer_id: str,
        currency: str | None = None,
        limit: int = 50,
        before_id: int | None = None,
    ):
        stmt = (
            select(WalletTransaction, Wallet.currency)
            .join(Wallet, Wallet.id == WalletTransaction.wallet_id)
            .where(Wallet.customer_id == customer_id)
        )
        if currency is not None:
            stmt = stmt.where(Wallet.currency == currency)
        if before_id is not None:
            stmt = stmt.where(WalletTransaction.id < before_id)
        stmt = stmt.order_by(WalletTransaction.id.desc()).limit(limit)
        result = await self.session.execute(stmt)
        return list(result.all())
