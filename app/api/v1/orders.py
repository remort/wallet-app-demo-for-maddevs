from http import HTTPStatus

from fastapi import APIRouter, Depends, HTTPException, Query

from app.db.session import managed_db_session
from app.dependencies import (
    get_customer_id,
    get_order_service,
    verify_api_key,
)
from app.schemas import (
    OrderCancelResponse,
    OrderCreate,
    OrderPayResponse,
    OrderResponse,
)
from app.services.order_service import OrderService

router = APIRouter(
    prefix="/api/v1", dependencies=[Depends(verify_api_key)], tags=["Orders API"]
)


@router.post("/orders", status_code=HTTPStatus.CREATED, response_model=OrderResponse)
@managed_db_session
async def create_order(
    data: OrderCreate,
    customer_id: str = Depends(get_customer_id),
    order_service: OrderService = Depends(get_order_service),
):
    order = await order_service.create_order(data, customer_id)
    return OrderResponse.model_validate(order)


@router.get("/orders", response_model=list[OrderResponse])
@managed_db_session
async def list_orders(
    customer_id: str = Depends(get_customer_id),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    order_service: OrderService = Depends(get_order_service),
):
    orders = await order_service.list_orders(customer_id, limit=limit, offset=offset)
    return [OrderResponse.model_validate(o) for o in orders]


@router.get("/orders/{order_id}", response_model=OrderResponse)
@managed_db_session
async def get_order(
    order_id: str,
    customer_id: str = Depends(get_customer_id),
    order_service: OrderService = Depends(get_order_service),
):
    order = await order_service.get_order(order_id, customer_id)
    if not order:
        raise HTTPException(
            status_code=404,
            detail={"code": "order_not_found", "message": "Order not found"},
        )
    return OrderResponse.model_validate(order)


@router.post("/orders/{order_id}/pay", response_model=OrderPayResponse)
@managed_db_session
async def pay_order(
    order_id: str,
    customer_id: str = Depends(get_customer_id),
    order_service: OrderService = Depends(get_order_service),
):
    order, balance, idempotent = await order_service.pay(order_id, customer_id)
    return OrderPayResponse(
        order_id=order.order_id,
        status=order.status,
        amount=order.amount,
        currency=order.currency,
        wallet_balance=balance,
        idempotent=idempotent,
    )


@router.post("/orders/{order_id}/cancel", response_model=OrderCancelResponse)
@managed_db_session
async def cancel_order(
    order_id: str,
    customer_id: str = Depends(get_customer_id),
    order_service: OrderService = Depends(get_order_service),
):
    order, refunded, balance, idempotent = await order_service.cancel(
        order_id, customer_id
    )
    return OrderCancelResponse(
        order_id=order.order_id,
        status=order.status,
        currency=order.currency,
        refunded_amount=refunded,
        wallet_balance=balance,
        idempotent=idempotent,
    )


@router.post("/orders/{order_id}/deliver", response_model=OrderResponse)
@managed_db_session
async def deliver_order(
    order_id: str,
    order_service: OrderService = Depends(get_order_service),
):
    order = await order_service.deliver(order_id)
    return OrderResponse.model_validate(order)
