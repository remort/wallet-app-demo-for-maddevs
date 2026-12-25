from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Wallet
from app.db.session import managed_db_session
from app.repositories.wallet_repository import WalletRepository


class WalletService:
    def __init__(self, session: AsyncSession):
        self.session = session
        self.wallet_repo = WalletRepository(session)

    @managed_db_session
    async def get_wallet(self, customer_id: str, currency: str = "USD") -> Wallet:
        wallet = await self.wallet_repo.get(customer_id, currency)
        if wallet is not None:
            return wallet
        return Wallet(
            customer_id=customer_id,
            currency=currency,
            balance=Decimal("0.00"),
        )

    @managed_db_session
    async def get_transactions(
        self,
        customer_id: str,
        currency: str | None = "USD",
        limit: int = 50,
        before_id: int | None = None,
    ):
        return await self.wallet_repo.list_transactions(
            customer_id, currency=currency, limit=limit, before_id=before_id
        )
