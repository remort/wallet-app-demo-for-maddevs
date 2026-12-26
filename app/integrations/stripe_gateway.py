import hashlib
import hmac
import json
import logging
import time
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from app.config import settings

log = logging.getLogger(__name__)


class StripeError(Exception):
    def __init__(self, code: str, message: str, status_code: int = 502):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


class WebhookSignatureError(Exception):
    pass


@dataclass
class StripePaymentIntent:
    id: str
    client_secret: str | None
    status: str
    last_payment_error: dict[str, Any] | None = None


@dataclass
class StripeEvent:
    id: str
    type: str
    payment_intent: dict[str, Any]


class StripeGateway(Protocol):
    async def create_payment_intent(
        self,
        amount_minor: int,
        currency: str,
        metadata: dict[str, str],
        idempotency_key: str,
        description: str = "",
    ) -> StripePaymentIntent: ...

    async def retrieve_payment_intent(self, intent_id: str) -> StripePaymentIntent: ...

    def verify_webhook(self, raw_body: bytes, signature: str) -> StripeEvent: ...

    async def aclose(self) -> None: ...


def verify_stripe_signature(
    raw_body: bytes, signature: str, secret: str, tolerance_seconds: int = 300
) -> None:
    if not signature:
        raise WebhookSignatureError("Missing Stripe-Signature header")
    if not secret:
        raise WebhookSignatureError("STRIPE_WEBHOOK_SECRET is not configured")

    timestamp = None
    signatures: list[str] = []
    for part in signature.split(","):
        if "=" not in part:
            continue
        key, value = part.strip().split("=", 1)
        if key == "t":
            timestamp = value
        elif key == "v1":
            signatures.append(value)

    if timestamp is None or not signatures:
        raise WebhookSignatureError("Invalid Stripe-Signature header")
    try:
        ts = int(timestamp)
    except ValueError as exc:
        raise WebhookSignatureError("Invalid Stripe-Signature timestamp") from exc
    if abs(int(time.time()) - ts) > tolerance_seconds:
        raise WebhookSignatureError("Stripe-Signature timestamp outside tolerance")

    signed_payload = f"{timestamp}.".encode() + raw_body
    expected = hmac.new(
        secret.encode("utf-8"), signed_payload, hashlib.sha256
    ).hexdigest()
    if not any(hmac.compare_digest(expected, sig) for sig in signatures):
        raise WebhookSignatureError("Invalid Stripe-Signature")


def _intent_from_dict(data: dict[str, Any]) -> StripePaymentIntent:
    return StripePaymentIntent(
        id=data["id"],
        client_secret=data.get("client_secret"),
        status=data.get("status", "requires_payment_method"),
        last_payment_error=data.get("last_payment_error"),
    )


class HttpStripeGateway:
    def __init__(
        self,
        secret_key: str | None = None,
        webhook_secret: str | None = None,
        api_base: str | None = None,
        timeout: float = 15.0,
    ):
        self.secret_key = secret_key if secret_key is not None else settings.STRIPE_SECRET_KEY
        self.webhook_secret = (
            webhook_secret
            if webhook_secret is not None
            else settings.STRIPE_WEBHOOK_SECRET
        )
        self.api_base = (api_base or settings.STRIPE_API_BASE).rstrip("/")
        self.timeout = timeout
        self._client: httpx.AsyncClient | None = None

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                auth=(self.secret_key, ""),
                timeout=self.timeout,
                limits=httpx.Limits(
                    max_connections=100,
                    max_keepalive_connections=20,
                    keepalive_expiry=30.0,
                ),
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
        self._client = None

    async def _request(
        self, method: str, path: str, *, data: dict | None = None,
        headers: dict | None = None,
    ) -> dict[str, Any]:
        if not self.secret_key:
            raise StripeError("stripe_not_configured", "STRIPE_SECRET_KEY is not configured", 503)
        try:
            response = await self._get_client().request(
                method,
                f"{self.api_base}{path}",
                data=data,
                headers=headers,
            )
        except httpx.HTTPError as exc:
            log.error("Stripe request failed: %s", exc)
            raise StripeError("stripe_unavailable", "Stripe API is unavailable", 502) from exc
        if response.status_code >= 400:
            try:
                error = response.json().get("error", {})
            except Exception:
                error = {}
            code = error.get("code") or error.get("type") or "stripe_error"
            message = error.get("message") or "Stripe API error"
            raise StripeError(code, message, 400 if response.status_code < 500 else 502)
        return response.json()

    async def create_payment_intent(
        self,
        amount_minor: int,
        currency: str,
        metadata: dict[str, str],
        idempotency_key: str,
        description: str = "",
    ) -> StripePaymentIntent:
        form: dict[str, str] = {
            "amount": str(amount_minor),
            "currency": currency.lower(),
            "automatic_payment_methods[enabled]": "true",
            "automatic_payment_methods[allow_redirects]": "never",
        }
        if description:
            form["description"] = description
        for k, v in metadata.items():
            form[f"metadata[{k}]"] = v
        data = await self._request(
            "POST",
            "/v1/payment_intents",
            data=form,
            headers={"Idempotency-Key": idempotency_key},
        )
        return _intent_from_dict(data)

    async def retrieve_payment_intent(self, intent_id: str) -> StripePaymentIntent:
        data = await self._request("GET", f"/v1/payment_intents/{intent_id}")
        return _intent_from_dict(data)

    def verify_webhook(self, raw_body: bytes, signature: str) -> StripeEvent:
        verify_stripe_signature(raw_body, signature, self.webhook_secret)
        try:
            event = json.loads(raw_body)
        except json.JSONDecodeError as exc:
            raise WebhookSignatureError("Invalid JSON payload") from exc
        obj = event.get("data", {}).get("object", {})
        return StripeEvent(
            id=event["id"],
            type=event["type"],
            payment_intent=obj,
        )
