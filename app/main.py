import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from starlette.middleware import Middleware

from app.api.v1 import demo, orders, payments, wallets, webhooks
from app.db.session import AsyncDBSession, DBSessionMiddleware, engine
from app.dependencies import get_stripe_gateway
from app.integrations.stripe_gateway import HttpStripeGateway

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)

DEMO_PAGE = Path(__file__).resolve().parent / "static" / "demo.html"


@asynccontextmanager
async def lifespan(app: FastAPI):
    log.info("Application started successfully")
    yield
    log.info("Shutting down...")
    gateway = get_stripe_gateway()
    if isinstance(gateway, HttpStripeGateway):
        await gateway.aclose()
    await engine.dispose()


app = FastAPI(
    lifespan=lifespan,
    middleware=[
        Middleware(
            DBSessionMiddleware,
            session_factory=AsyncDBSession,
        )
    ],
)
app.include_router(payments.router)
app.include_router(orders.router)
app.include_router(wallets.router)
app.include_router(webhooks.router)
app.include_router(demo.router)


@app.get("/", include_in_schema=False)
@app.get("/demo", include_in_schema=False)
async def demo_page():
    return FileResponse(DEMO_PAGE)
