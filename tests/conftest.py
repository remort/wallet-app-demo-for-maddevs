import hashlib
import hmac
import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import psycopg2
import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url

ROOT = Path(__file__).resolve().parents[1]
TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql+asyncpg://payment_user:payment_pass@localhost:5432/payment_test",
)
WEBHOOK_SECRET = "whsec_test_secret"

os.environ["DATABASE_URL"] = TEST_DATABASE_URL
os.environ["STRIPE_WEBHOOK_SECRET"] = WEBHOOK_SECRET
os.environ["STRIPE_SECRET_KEY"] = "sk_test_dummy"

from app.config import settings  # noqa: E402
from app.db.session import engine  # noqa: E402
from app.dependencies import get_stripe_gateway  # noqa: E402
from app.integrations.stripe_gateway import (  # noqa: E402
    StripeError,
    StripeEvent,
    StripePaymentIntent,
    verify_stripe_signature,
)
from app.main import app  # noqa: E402


def sign_payload(raw_body: bytes, timestamp: int | None = None) -> str:
    ts = int(time.time()) if timestamp is None else timestamp
    expected = hmac.new(
        WEBHOOK_SECRET.encode(),
        f"{ts}.".encode() + raw_body,
        hashlib.sha256,
    ).hexdigest()
    return f"t={ts},v1={expected}"


@dataclass
class FakeIntentRecord:
    intent: StripePaymentIntent
    metadata: dict[str, str]


class FakeStripeGateway:
    def __init__(self):
        self.by_idempotency_key: dict[str, FakeIntentRecord] = {}
        self.by_intent_id: dict[str, FakeIntentRecord] = {}
        self.create_calls: list[str] = []
        self.retrieve_calls: list[str] = []
        self.next_error: StripeError | None = None
        self.before_create = None
        self.before_retrieve = None
        self._counter = 0

    async def create_payment_intent(
        self,
        amount_minor: int,
        currency: str,
        metadata: dict[str, str],
        idempotency_key: str,
        description: str = "",
    ) -> StripePaymentIntent:
        self.create_calls.append(idempotency_key)
        if self.before_create is not None:
            await self.before_create(metadata)
        if self.next_error is not None:
            error = self.next_error
            self.next_error = None
            raise error
        if idempotency_key in self.by_idempotency_key:
            return self.by_idempotency_key[idempotency_key].intent
        self._counter += 1
        intent = StripePaymentIntent(
            id=f"pi_test_{self._counter}",
            client_secret=f"pi_test_{self._counter}_secret",
            status="requires_payment_method",
        )
        record = FakeIntentRecord(intent=intent, metadata=dict(metadata))
        self.by_idempotency_key[idempotency_key] = record
        self.by_intent_id[intent.id] = record
        return intent

    async def retrieve_payment_intent(self, intent_id: str) -> StripePaymentIntent:
        self.retrieve_calls.append(intent_id)
        if self.before_retrieve is not None:
            await self.before_retrieve(intent_id)
        record = self.by_intent_id[intent_id]
        return record.intent

    def verify_webhook(self, raw_body: bytes, signature: str) -> StripeEvent:
        verify_stripe_signature(raw_body, signature, WEBHOOK_SECRET)
        event = json.loads(raw_body)
        return StripeEvent(
            id=event["id"],
            type=event["type"],
            payment_intent=event.get("data", {}).get("object", {}),
        )

    async def aclose(self) -> None:
        return None

    def intent_for_payment(self, payment_id: str) -> StripePaymentIntent:
        for record in self.by_intent_id.values():
            if record.metadata.get("payment_id") == payment_id:
                return record.intent
        raise AssertionError(f"No Stripe intent for payment {payment_id}")

    def mark_succeeded(self, intent_id: str):
        record = self.by_intent_id[intent_id]
        record.intent.status = "succeeded"
        record.intent.last_payment_error = None

    def mark_failed(self, intent_id: str, decline_code: str = "generic_decline"):
        record = self.by_intent_id[intent_id]
        record.intent.status = "requires_payment_method"
        record.intent.last_payment_error = {
            "code": "card_declined",
            "decline_code": decline_code,
            "message": "Your card was declined.",
        }


@pytest.fixture(scope="session", autouse=True)
def prepared_database():
    url = make_url(TEST_DATABASE_URL)
    conn = psycopg2.connect(
        dbname="postgres",
        user=url.username,
        password=url.password,
        host=url.host,
        port=url.port or 5432,
    )
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (url.database,))
            if cur.fetchone() is None:
                cur.execute(f'CREATE DATABASE "{url.database}"')
    finally:
        conn.close()

    env = dict(os.environ)
    env["DATABASE_URL"] = TEST_DATABASE_URL
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=ROOT,
        env=env,
        check=True,
    )


@pytest.fixture(autouse=True)
async def clean_database(prepared_database):
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "TRUNCATE TABLE wallet_transactions, wallets, orders, stripe_webhook_events, "
                "payments RESTART IDENTITY CASCADE"
            )
        )
    await engine.dispose()
    yield
    await engine.dispose()


@pytest.fixture
def fake_gateway():
    return FakeStripeGateway()


@pytest.fixture
async def client(fake_gateway):
    app.dependency_overrides[get_stripe_gateway] = lambda: fake_gateway
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http_client:
        yield http_client
    app.dependency_overrides.clear()


@pytest.fixture
def api_headers():
    def _make(customer_id: str = "buyer-1", idempotency_key: str | None = None):
        headers = {
            "X-API-Key": settings.API_KEY,
            "X-Customer-Id": customer_id,
        }
        if idempotency_key is not None:
            headers["Idempotency-Key"] = idempotency_key
        return headers

    return _make


async def post_stripe_event(
    client: httpx.AsyncClient, event: dict[str, Any], signature: str | None = None
):
    body = json.dumps(event).encode()
    headers = {"Content-Type": "application/json"}
    headers["Stripe-Signature"] = signature if signature is not None else sign_payload(body)
    return await client.post("/api/v1/webhooks/stripe", content=body, headers=headers)


async def create_topup(
    client: httpx.AsyncClient,
    api_headers,
    amount: str = "100.00",
    customer_id: str = "buyer-1",
    idempotency_key: str = "topup-1",
):
    payload: dict[str, Any] = {
        "amount": amount,
        "currency": "USD",
        "description": "Top up",
    }
    response = await client.post(
        "/api/v1/payments",
        json=payload,
        headers=api_headers(customer_id, idempotency_key),
    )
    assert response.status_code == 201, response.text
    return response.json()


async def confirm_topup(
    client: httpx.AsyncClient,
    fake_gateway: FakeStripeGateway,
    api_headers,
    payment_id: str,
    customer_id: str = "buyer-1",
    event_id: str | None = None,
    event_type: str = "payment_intent.succeeded",
):
    intent = fake_gateway.intent_for_payment(payment_id)
    intent_obj = {
        "id": intent.id,
        "object": "payment_intent",
        "status": "succeeded" if event_type == "payment_intent.succeeded" else "requires_payment_method",
        "metadata": {"payment_id": payment_id},
    }
    if event_type == "payment_intent.payment_failed":
        intent_obj["last_payment_error"] = {
            "code": "card_declined",
            "decline_code": "generic_decline",
            "message": "Your card was declined.",
        }
    event = {
        "id": event_id or f"evt_{payment_id}_{event_type}",
        "type": event_type,
        "data": {"object": intent_obj},
    }
    response = await post_stripe_event(client, event)
    assert response.status_code == 200, response.text
    return response


async def fund_wallet(
    client: httpx.AsyncClient,
    fake_gateway: FakeStripeGateway,
    api_headers,
    amount: str = "100.00",
    customer_id: str = "buyer-1",
    idempotency_key: str | None = None,
):
    key = idempotency_key or f"fund-{amount}"
    payment = await create_topup(
        client, api_headers, amount, customer_id, key
    )
    await confirm_topup(client, fake_gateway, api_headers, payment["payment_id"], customer_id)
    return payment["payment_id"]
