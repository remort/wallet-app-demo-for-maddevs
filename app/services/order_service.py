import uuid
from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import TransactionType, Order, OrderStatus
from app.db.session import managed_db_session, utcnow
from app.repositories.order_repository import OrderRepository
from app.repositories.wallet_repository import WalletRepository
from app.schemas import OrderCreate


class OrderService:
    def __init__(self, session: AsyncSession):
        self.session = session
        self.order_repo = OrderRepository(session)
        self.wallet_repo = WalletRepository(session)

    @managed_db_session
    async def create_order(self, data: OrderCreate, customer_id: str) -> Order:
        order = Order(
            order_id=str(uuid.uuid4()),
            customer_id=customer_id,
            amount=data.amount,
            currency=data.currency,
            description=data.description,
            status=OrderStatus.AWAITING_PAYMENT,
        )
        await self.order_repo.create(order)
        return order

    @managed_db_session
    async def get_order(self, order_id: str, customer_id: str) -> Order | None:
        return await self.order_repo.get(order_id, customer_id)

    @managed_db_session
    async def list_orders(
        self, customer_id: str, limit: int = 50, offset: int = 0
    ) -> list[Order]:
        return await self.order_repo.list_by_customer(customer_id, limit, offset)

    @managed_db_session
    async def pay(self, order_id: str, customer_id: str) -> tuple[Order, Decimal, bool]:
        order = await self.order_repo.lock(order_id, customer_id)
        if order is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "order_not_found", "message": "Order not found"},
            )
        if order.status == OrderStatus.PAID:
            wallet = await self.wallet_repo.get(customer_id, order.currency)
            balance = wallet.balance if wallet else Decimal("0.00")
            return order, balance, True
        if order.status == OrderStatus.CANCELLED:
            raise HTTPException(
                status_code=409,
                detail={"code": "order_cancelled", "message": "Order is cancelled"},
            )
        if order.status == OrderStatus.DELIVERED:
            raise HTTPException(
                status_code=409,
                detail={"code": "order_delivered", "message": "Order is delivered"},
            )

        wallet = await self.wallet_repo.get_or_create_for_update(
            customer_id, order.currency
        )
        if wallet.balance < order.amount:
            raise HTTPException(
                status_code=402,
                detail={
                    "code": "insufficient_funds",
                    "message": "Insufficient funds",
                    "balance": str(wallet.balance),
                    "required": str(order.amount),
                },
            )

        now = utcnow()
        wallet.balance = wallet.balance - order.amount
        wallet.updated_at = now
        await self.wallet_repo.add_transaction(
            wallet_id=wallet.id,
            kind=TransactionType.ORDER_PAYMENT,
            amount=-order.amount,
            balance_after=wallet.balance,
            reference_id=order.order_id,
            description=order.description,
        )
        order.status = OrderStatus.PAID
        order.paid_at = now
        return order, wallet.balance, False

    @managed_db_session
    async def cancel(
        self, order_id: str, customer_id: str
    ) -> tuple[Order, Decimal, Decimal, bool]:
        order = await self.order_repo.lock(order_id, customer_id)
        if order is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "order_not_found", "message": "Order not found"},
            )
        if order.status == OrderStatus.CANCELLED:
            wallet = await self.wallet_repo.get(customer_id, order.currency)
            balance = wallet.balance if wallet else Decimal("0.00")
            refunded = order.amount if order.paid_at is not None else Decimal("0.00")
            return order, refunded, balance, True
        if order.status == OrderStatus.DELIVERED:
            raise HTTPException(
                status_code=409,
                detail={"code": "order_delivered", "message": "Order is delivered"},
            )
        now = utcnow()
        if order.status == OrderStatus.AWAITING_PAYMENT:
            order.status = OrderStatus.CANCELLED
            order.cancelled_at = now
            wallet = await self.wallet_repo.get(customer_id, order.currency)
            balance = wallet.balance if wallet else Decimal("0.00")
            return order, Decimal("0.00"), balance, False

        wallet = await self.wallet_repo.get_or_create_for_update(
            customer_id, order.currency
        )
        wallet.balance = wallet.balance + order.amount
        wallet.updated_at = now
        await self.wallet_repo.add_transaction(
            wallet_id=wallet.id,
            kind=TransactionType.ORDER_REFUND,
            amount=order.amount,
            balance_after=wallet.balance,
            reference_id=order.order_id,
            description=order.description,
        )
        order.status = OrderStatus.CANCELLED
        order.cancelled_at = now
        return order, order.amount, wallet.balance, False

    @managed_db_session
    async def deliver(self, order_id: str) -> Order:
        order = await self.order_repo.lock(order_id)
        if order is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "order_not_found", "message": "Order not found"},
            )
        if order.status == OrderStatus.DELIVERED:
            return order
        if order.status == OrderStatus.CANCELLED:
            raise HTTPException(
                status_code=409,
                detail={"code": "order_cancelled", "message": "Order is cancelled"},
            )
        if order.status != OrderStatus.PAID:
            raise HTTPException(
                status_code=409,
                detail={"code": "order_not_paid", "message": "Order is not paid"},
            )
        order.status = OrderStatus.DELIVERED
        order.delivered_at = utcnow()
        return order
