from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.db.models import OrderStatus, PaymentStatus


class PaymentCreate(BaseModel):
    amount: Decimal = Field(..., gt=0, max_digits=14, decimal_places=2)
    currency: Literal["USD"] = "USD"
    description: str = Field(default="", max_length=255)


class PaymentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    payment_id: str
    status: PaymentStatus
    amount: Decimal
    currency: str
    description: str
    client_secret: str | None = None
    failure_code: str | None = None
    failure_message: str | None = None
    created_at: datetime
    processed_at: datetime | None = None


class PaymentCreateResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    payment_id: str
    status: PaymentStatus
    amount: Decimal
    currency: str
    client_secret: str | None
    created_at: datetime


class PaymentDetailResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    payment_id: str
    status: PaymentStatus
    created_at: datetime
    processed_at: datetime | None
    amount: Decimal
    currency: str
    description: str
    client_secret: str | None = None
    failure_code: str | None
    failure_message: str | None


class OrderCreate(BaseModel):
    amount: Decimal = Field(..., gt=0, max_digits=14, decimal_places=2)
    currency: Literal["USD"] = "USD"
    description: str | None = Field(default=None, max_length=255)


class OrderResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    order_id: str
    customer_id: str
    status: OrderStatus
    amount: Decimal
    currency: str
    description: str | None
    created_at: datetime
    paid_at: datetime | None
    cancelled_at: datetime | None
    delivered_at: datetime | None


class OrderPayResponse(BaseModel):
    order_id: str
    status: OrderStatus
    amount: Decimal
    currency: str
    wallet_balance: Decimal
    idempotent: bool = False


class OrderCancelResponse(BaseModel):
    order_id: str
    status: OrderStatus
    currency: str
    refunded_amount: Decimal
    wallet_balance: Decimal
    idempotent: bool = False


class WalletResponse(BaseModel):
    customer_id: str
    currency: str
    balance: Decimal


class WalletTransactionResponse(BaseModel):
    id: int
    kind: str
    amount: Decimal
    balance_after: Decimal
    currency: str
    reference_id: str
    description: str | None
    created_at: datetime


class WalletHistoryResponse(BaseModel):
    items: list[WalletTransactionResponse]
