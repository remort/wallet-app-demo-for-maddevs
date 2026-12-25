from http import HTTPStatus

from fastapi import APIRouter, Depends, HTTPException, Query

from app.db.session import managed_db_session
from app.dependencies import (
    get_customer_id,
    get_idempotency_key,
    get_payment_service,
    verify_api_key,
)
from app.schemas import (
    PaymentCreate,
    PaymentCreateResponse,
    PaymentDetailResponse,
    PaymentResponse,
)
from app.services.payment_service import PaymentService

router = APIRouter(
    prefix="/api/v1", dependencies=[Depends(verify_api_key)], tags=["Payments API"]
)


@router.post(
    "/payments", status_code=HTTPStatus.CREATED, response_model=PaymentCreateResponse
)
@managed_db_session
async def create_payment(
    payment_data: PaymentCreate,
    customer_id: str = Depends(get_customer_id),
    idempotency_key: str = Depends(get_idempotency_key),
    payment_service: PaymentService = Depends(get_payment_service),
):
    payment = await payment_service.create_payment(
        payment_data, customer_id, idempotency_key
    )
    return PaymentCreateResponse(
        payment_id=payment.payment_id,
        status=payment.status,
        amount=payment.amount,
        currency=payment.currency,
        client_secret=payment.stripe_client_secret,
        created_at=payment.created_at,
    )


@router.get("/payments", response_model=list[PaymentResponse])
@managed_db_session
async def list_payments(
    customer_id: str = Depends(get_customer_id),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    payment_service: PaymentService = Depends(get_payment_service),
):
    payments = await payment_service.list_payments(
        customer_id, limit=limit, offset=offset
    )
    return [PaymentResponse.model_validate(p) for p in payments]


@router.get("/payments/{payment_id}", response_model=PaymentDetailResponse)
@managed_db_session
async def get_payment(
    payment_id: str,
    customer_id: str = Depends(get_customer_id),
    payment_service: PaymentService = Depends(get_payment_service),
):
    payment = await payment_service.get_payment(payment_id, customer_id)
    if not payment:
        raise HTTPException(status_code=404, detail="Payment not found")
    return PaymentDetailResponse.model_validate(payment)
