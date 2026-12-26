import re
from functools import lru_cache
from http import HTTPStatus
from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request
from fastapi.security import APIKeyHeader
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.integrations.stripe_gateway import HttpStripeGateway, StripeGateway
from app.services.order_service import OrderService
from app.services.payment_service import PaymentService
from app.services.wallet_service import WalletService

api_key_header = APIKeyHeader(name="X-API-Key")
_customer_re = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def verify_api_key(api_key: str = Depends(api_key_header)) -> bool:
    if not api_key or api_key != settings.API_KEY:
        raise HTTPException(
            status_code=HTTPStatus.UNAUTHORIZED, detail="Invalid API Key"
        )
    return True


def get_idempotency_key(
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
):
    if not idempotency_key or not idempotency_key.strip():
        raise HTTPException(
            status_code=HTTPStatus.BAD_REQUEST,
            detail="Idempotency-Key header required",
        )
    return idempotency_key.strip()


def get_customer_id(
    customer_id: Annotated[str, Header(alias="X-Customer-Id")],
) -> str:
    customer_id = customer_id.strip()
    if not _customer_re.fullmatch(customer_id):
        raise HTTPException(
            status_code=HTTPStatus.BAD_REQUEST,
            detail={"code": "invalid_customer_id", "message": "Invalid X-Customer-Id"},
        )
    return customer_id


def db_session_dependency(request: Request) -> AsyncSession:
    return request.scope["db_session"]


@lru_cache(maxsize=1)
def get_stripe_gateway() -> StripeGateway:
    # One shared gateway (and one pooled httpx client) per process.
    return HttpStripeGateway()


def get_payment_service(
    db_session: AsyncSession = Depends(db_session_dependency),
    gateway: StripeGateway = Depends(get_stripe_gateway),
) -> PaymentService:
    return PaymentService(db_session, gateway)


def get_wallet_service(
    db_session: AsyncSession = Depends(db_session_dependency),
) -> WalletService:
    return WalletService(db_session)


def get_order_service(
    db_session: AsyncSession = Depends(db_session_dependency),
) -> OrderService:
    return OrderService(db_session)
