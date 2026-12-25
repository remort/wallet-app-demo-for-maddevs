import logging

from fastapi import APIRouter, Depends, HTTPException, Request

from app.db.session import managed_db_session
from app.dependencies import (
    get_payment_service,
    get_stripe_gateway,
)
from app.integrations.stripe_gateway import StripeGateway, WebhookSignatureError
from app.services.payment_service import PaymentService

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/webhooks", tags=["Webhooks"])


@router.post("/stripe")
@managed_db_session
async def stripe_webhook(
    request: Request,
    gateway: StripeGateway = Depends(get_stripe_gateway),
    payment_service: PaymentService = Depends(get_payment_service),
):
    raw_body = await request.body()
    signature = request.headers.get("Stripe-Signature", "")
    try:
        event = gateway.verify_webhook(raw_body, signature)
    except WebhookSignatureError as exc:
        raise HTTPException(
            status_code=400,
            detail={"code": "invalid_signature", "message": str(exc)},
        ) from exc
    try:
        await payment_service.process_stripe_event(event)
    except Exception:
        log.exception("Failed to process Stripe webhook %s", event.id)
        raise
    return {"received": True}
