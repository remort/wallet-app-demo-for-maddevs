import logging
import uuid
from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import TransactionType, Payment, PaymentStatus
from app.db.session import managed_db_session, utcnow
from app.integrations.stripe_gateway import (
    StripeError,
    StripeEvent,
    StripeGateway,
)
from app.repositories.payment_repository import PaymentRepository
from app.repositories.wallet_repository import WalletRepository
from app.repositories.webhook_event_repository import WebhookEventRepository
from app.schemas import PaymentCreate

log = logging.getLogger(__name__)


class PaymentService:
    def __init__(self, session: AsyncSession, gateway: StripeGateway):
        self.session = session
        self.gateway = gateway
        self.payment_repo = PaymentRepository(session)
        self.wallet_repo = WalletRepository(session)
        self.webhook_repo = WebhookEventRepository(session)

    async def create_payment(
        self,
        create_data: PaymentCreate,
        customer_id: str,
        idempotency_key: str,
    ) -> Payment:
        # Keep the Stripe HTTP call outside a DB transaction: commit the pending
        # payment first, call Stripe, then persist the intent in a short transaction.
        async with self.session.begin():
            payment_id = str(uuid.uuid4())
            payment, inserted = await self.payment_repo.create_idempotent(
                payment_id=payment_id,
                customer_id=customer_id,
                idempotency_key=idempotency_key,
                values={
                    "amount": create_data.amount,
                    "currency": create_data.currency,
                    "description": create_data.description or "",
                    "status": PaymentStatus.PENDING,
                },
            )
            if not inserted:
                if (
                    payment.amount != create_data.amount
                    or payment.currency != create_data.currency
                    or payment.description != (create_data.description or "")
                ):
                    raise HTTPException(
                        status_code=409,
                        detail={
                            "code": "idempotency_conflict",
                            "message": "Idempotency-Key was used with different payload",
                        },
                    )

        if payment.stripe_client_secret is not None:
            return payment

        amount_minor = int((payment.amount * Decimal("100")).to_integral_exact())
        try:
            intent = await self.gateway.create_payment_intent(
                amount_minor=amount_minor,
                currency=payment.currency,
                metadata={
                    "payment_id": payment.payment_id,
                    "customer_id": payment.customer_id,
                },
                idempotency_key=f"topup:{payment.payment_id}",
                description=payment.description,
            )
        except StripeError as exc:
            raise HTTPException(
                status_code=400 if exc.status_code == 400 else 502,
                detail={"code": exc.code, "message": exc.message},
            ) from exc

        async with self.session.begin():
            locked = await self.payment_repo.get_by_db_id(payment.id, for_update=True)
            if locked is None:
                raise RuntimeError("Payment disappeared")
            if locked.stripe_payment_intent_id is None:
                locked.stripe_payment_intent_id = intent.id
                locked.stripe_client_secret = intent.client_secret
            payment = locked
        return payment

    async def get_payment(self, payment_id: str, customer_id: str) -> Payment:
        async with self.session.begin():
            payment = await self.payment_repo.get_by_id(payment_id, customer_id)
            if payment is None:
                raise HTTPException(
                    status_code=404,
                    detail={"code": "payment_not_found", "message": "Payment not found"},
                )
            payment_db_id = payment.id
            intent_id = (
                payment.stripe_payment_intent_id
                if payment.status != PaymentStatus.SUCCEEDED
                else None
            )

        if intent_id:
            try:
                # Network call happens outside the transaction and without row locks.
                intent = await self.gateway.retrieve_payment_intent(intent_id)
            except StripeError as exc:
                log.warning("Unable to sync payment %s: %s", payment_id, exc)
            else:
                async with self.session.begin():
                    locked = await self.payment_repo.get_by_db_id(
                        payment_db_id, for_update=True
                    )
                    if locked is not None:
                        await self._apply_intent_snapshot_locked(locked, intent)
                        payment = locked

        return payment

    @managed_db_session
    async def list_payments(
        self, customer_id: str, limit: int = 50, offset: int = 0
    ) -> list[Payment]:
        return await self.payment_repo.list_by_customer(
            customer_id, limit=limit, offset=offset
        )

    @managed_db_session
    async def process_stripe_event(self, event: StripeEvent) -> None:
        intent = event.payment_intent or {}
        intent_id = intent.get("id")
        metadata = intent.get("metadata") or {}
        payment_ref = metadata.get("payment_id")
        inserted = await self.webhook_repo.insert_if_new(
            event_id=event.id,
            event_type=event.type,
            payment_id=payment_ref,
            payload={
                "id": event.id,
                "type": event.type,
                "data": {"object": intent},
            },
        )
        if not inserted:
            return
        if event.type not in (
            "payment_intent.succeeded",
            "payment_intent.payment_failed",
            "payment_intent.canceled",
        ):
            return
        payment = None
        if intent_id:
            payment = await self.payment_repo.get_by_intent_id(
                intent_id, for_update=True
            )
        if payment is None and payment_ref:
            payment = await self.payment_repo.get_by_id(
                payment_ref, for_update=True
            )
        if payment is None:
            log.warning(
                "Stripe event %s references unknown payment %s/%s",
                event.id,
                intent_id,
                payment_ref,
            )
            return

        if event.type == "payment_intent.succeeded":
            await self._apply_success_locked(payment)
        elif event.type == "payment_intent.payment_failed":
            error = intent.get("last_payment_error") or {}
            code = error.get("decline_code") or error.get("code") or "payment_failed"
            message = error.get("message") or "Payment failed"
            await self._apply_failure_locked(payment, code, message)
        elif event.type == "payment_intent.canceled":
            await self._apply_failure_locked(
                payment, "canceled", "Payment intent was canceled"
            )

    async def _apply_intent_snapshot_locked(self, payment: Payment, intent) -> None:
        if intent.status == "succeeded":
            await self._apply_success_locked(payment)
        elif intent.status == "canceled":
            await self._apply_failure_locked(
                payment, "canceled", "Payment intent was canceled"
            )
        elif intent.last_payment_error:
            error = intent.last_payment_error
            code = error.get("decline_code") or error.get("code") or "payment_failed"
            message = error.get("message") or "Payment failed"
            await self._apply_failure_locked(payment, code, message)

    async def _apply_success_locked(self, payment: Payment) -> None:
        if payment.status == PaymentStatus.SUCCEEDED:
            return
        now = utcnow()
        wallet = await self.wallet_repo.get_or_create_for_update(
            payment.customer_id, payment.currency
        )
        wallet.balance = wallet.balance + payment.amount
        wallet.updated_at = now
        await self.wallet_repo.add_transaction(
            wallet_id=wallet.id,
            kind=TransactionType.TOPUP,
            amount=payment.amount,
            balance_after=wallet.balance,
            reference_id=payment.payment_id,
            description=payment.description,
        )
        payment.status = PaymentStatus.SUCCEEDED
        payment.processed_at = now
        payment.failure_code = None
        payment.failure_message = None

    async def _apply_failure_locked(
        self, payment: Payment, code: str, message: str
    ) -> None:
        if payment.status == PaymentStatus.SUCCEEDED:
            return
        if payment.status == PaymentStatus.FAILED:
            payment.failure_code = code
            payment.failure_message = message
            return
        now = utcnow()
        payment.status = PaymentStatus.FAILED
        payment.failure_code = code
        payment.failure_message = message
        payment.processed_at = now
