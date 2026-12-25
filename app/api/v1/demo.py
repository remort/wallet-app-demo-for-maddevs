from fastapi import APIRouter

from app.config import settings

router = APIRouter(prefix="/api/v1/demo", tags=["Demo"])


@router.get("/config")
async def demo_config():
    """Конфигурация локальной demo-страницы.

    Внимание: отдаёт API_KEY браузеру — использовать только для локального демо.
    """
    publishable_key = settings.STRIPE_PUBLISHABLE_KEY
    if not publishable_key.startswith("pk_"):
        publishable_key = ""
    return {
        "publishable_key": publishable_key,
        "api_key": settings.API_KEY,
        "currency": "USD",
    }
