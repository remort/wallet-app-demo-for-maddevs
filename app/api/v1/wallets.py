from fastapi import APIRouter, Depends, Query

from app.db.session import managed_db_session
from app.dependencies import (
    get_customer_id,
    get_wallet_service,
    verify_api_key,
)
from app.schemas import (
    WalletHistoryResponse,
    WalletResponse,
    WalletTransactionResponse,
)
from app.services.wallet_service import WalletService

router = APIRouter(
    prefix="/api/v1", dependencies=[Depends(verify_api_key)], tags=["Wallet API"]
)


@router.get("/wallet", response_model=WalletResponse)
@managed_db_session
async def get_wallet(
    customer_id: str = Depends(get_customer_id),
    wallet_service: WalletService = Depends(get_wallet_service),
):
    wallet = await wallet_service.get_wallet(customer_id, "USD")
    return WalletResponse(
        customer_id=customer_id, currency=wallet.currency, balance=wallet.balance
    )


@router.get("/wallet/transactions", response_model=WalletHistoryResponse)
@managed_db_session
async def get_wallet_transactions(
    customer_id: str = Depends(get_customer_id),
    limit: int = Query(default=50, ge=1, le=200),
    before_id: int | None = Query(default=None),
    wallet_service: WalletService = Depends(get_wallet_service),
):
    rows = await wallet_service.get_transactions(
        customer_id, currency="USD", limit=limit, before_id=before_id
    )
    items = [
        WalletTransactionResponse(
            id=tx.id,
            kind=tx.kind.value if hasattr(tx.kind, "value") else str(tx.kind),
            amount=tx.amount,
            balance_after=tx.balance_after,
            currency=currency,
            reference_id=tx.reference_id,
            description=tx.description,
            created_at=tx.created_at,
        )
        for tx, currency in rows
    ]
    return WalletHistoryResponse(items=items)
