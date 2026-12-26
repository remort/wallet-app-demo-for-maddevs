import asyncio
from decimal import Decimal

from sqlalchemy import select

from app.db.models import Payment, PaymentStatus
from app.db.session import AsyncDBSession
from app.integrations.stripe_gateway import HttpStripeGateway, StripeError
from tests.conftest import (
    confirm_topup,
    create_topup,
    fund_wallet,
    post_stripe_event,
)


def dec(value):
    return Decimal(str(value))


async def test_basic_auth_customer_and_wallet(client, api_headers):
    r = await client.get("/api/v1/wallet")
    assert r.status_code in (401, 403)

    r = await client.get(
        "/api/v1/wallet", headers={"X-API-Key": "wrong", "X-Customer-Id": "buyer-1"}
    )
    assert r.status_code == 401

    r = await client.get("/api/v1/wallet", headers={"X-API-Key": api_headers()["X-API-Key"]})
    assert r.status_code == 422

    r = await client.get("/api/v1/wallet", headers=api_headers("bad customer!"))
    assert r.status_code == 400

    r = await client.get("/api/v1/wallet", headers=api_headers())
    assert r.status_code == 200
    assert r.json()["currency"] == "USD"
    assert dec(r.json()["balance"]) == Decimal("0")

    r = await client.get("/api/v1/wallet/transactions", headers=api_headers())
    assert r.status_code == 200
    assert r.json() == {"items": []}


async def test_topup_lifecycle_duplicate_webhook_and_history(
    client, fake_gateway, api_headers
):
    payment = await create_topup(client, api_headers, "100.00")
    payment_id = payment["payment_id"]
    assert payment["status"] == "pending"
    assert payment["client_secret"] == fake_gateway.intent_for_payment(payment_id).client_secret
    assert dec(payment["amount"]) == Decimal("100.00")

    r = await client.get("/api/v1/wallet", headers=api_headers())
    assert dec(r.json()["balance"]) == Decimal("0")
    r = await client.get(f"/api/v1/payments/{payment_id}", headers=api_headers())
    assert r.status_code == 200
    assert r.json()["status"] == "pending"

    await confirm_topup(client, fake_gateway, api_headers, payment_id, event_id="evt_1")

    r = await client.get(f"/api/v1/payments/{payment_id}", headers=api_headers())
    assert r.json()["status"] == "succeeded"
    r = await client.get("/api/v1/wallet", headers=api_headers())
    assert dec(r.json()["balance"]) == Decimal("100.00")

    # duplicate same event id
    await confirm_topup(client, fake_gateway, api_headers, payment_id, event_id="evt_1")
    # duplicate confirmation of same payment with a new event id
    await confirm_topup(client, fake_gateway, api_headers, payment_id, event_id="evt_2")

    r = await client.get("/api/v1/wallet", headers=api_headers())
    assert dec(r.json()["balance"]) == Decimal("100.00")
    r = await client.get("/api/v1/wallet/transactions", headers=api_headers())
    items = r.json()["items"]
    assert len(items) == 1
    assert items[0]["kind"] == "topup"
    assert dec(items[0]["amount"]) == Decimal("100.00")
    assert items[0]["reference_id"] == payment_id


async def test_topup_decline_then_retry_success(
    client, fake_gateway, api_headers
):
    payment = await create_topup(client, api_headers, "50.00", idempotency_key="topup-decline")
    payment_id = payment["payment_id"]
    intent = fake_gateway.intent_for_payment(payment_id)
    fake_gateway.mark_failed(intent.id)

    await confirm_topup(
        client,
        fake_gateway,
        api_headers,
        payment_id,
        event_id="evt_failed",
        event_type="payment_intent.payment_failed",
    )
    r = await client.get(f"/api/v1/payments/{payment_id}", headers=api_headers())
    assert r.json()["status"] == "failed"
    assert r.json()["failure_code"] == "generic_decline"
    r = await client.get("/api/v1/wallet", headers=api_headers())
    assert dec(r.json()["balance"]) == Decimal("0")
    r = await client.get("/api/v1/wallet/transactions", headers=api_headers())
    assert r.json()["items"] == []

    fake_gateway.mark_succeeded(intent.id)
    await confirm_topup(
        client, fake_gateway, api_headers, payment_id, event_id="evt_retry_succeeded"
    )
    r = await client.get(f"/api/v1/payments/{payment_id}", headers=api_headers())
    assert r.json()["status"] == "succeeded"
    r = await client.get("/api/v1/wallet", headers=api_headers())
    assert dec(r.json()["balance"]) == Decimal("50.00")
    r = await client.get("/api/v1/wallet/transactions", headers=api_headers())
    assert len(r.json()["items"]) == 1


async def test_payment_get_syncs_stripe_status(client, fake_gateway, api_headers):
    payment = await create_topup(client, api_headers, "30.00", idempotency_key="sync-1")
    payment_id = payment["payment_id"]
    intent = fake_gateway.intent_for_payment(payment_id)
    fake_gateway.mark_succeeded(intent.id)

    r = await client.get(f"/api/v1/payments/{payment_id}", headers=api_headers())
    assert r.status_code == 200
    assert r.json()["status"] == "succeeded"
    r = await client.get("/api/v1/wallet", headers=api_headers())
    assert dec(r.json()["balance"]) == Decimal("30.00")


async def test_idempotent_payment_create_and_conflict(
    client, fake_gateway, api_headers
):
    headers = api_headers("buyer-1", "same-key")
    payload = {"amount": "100.00", "currency": "USD", "description": "Top up"}
    r1, r2 = await asyncio.gather(
        client.post("/api/v1/payments", json=payload, headers=headers),
        client.post("/api/v1/payments", json=payload, headers=headers),
    )
    assert r1.status_code == 201 and r2.status_code == 201
    assert r1.json()["payment_id"] == r2.json()["payment_id"]
    assert r1.json()["client_secret"] == r2.json()["client_secret"]
    assert len(fake_gateway.by_intent_id) == 1

    r = await client.post(
        "/api/v1/payments",
        json={"amount": "101.00", "currency": "USD", "description": "Top up"},
        headers=headers,
    )
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "idempotency_conflict"

    r = await client.get("/api/v1/payments", headers=api_headers("buyer-1"))
    assert r.status_code == 200
    assert len(r.json()) == 1


async def test_stripe_http_calls_do_not_hold_db_transaction(
    client, fake_gateway, api_headers
):
    seen_status = {}

    async def check_create(metadata):
        async with AsyncDBSession() as session:
            payment = await session.scalar(
                select(Payment).where(Payment.payment_id == metadata["payment_id"])
            )
            seen_status["value"] = payment.status if payment else None

    fake_gateway.before_create = check_create
    payment = await create_topup(
        client, api_headers, "10.00", idempotency_key="tx-outside-create"
    )
    assert seen_status["value"] == PaymentStatus.PENDING

    async def check_retrieve(intent_id):
        # No transaction/lock must stay open while Stripe is being called.
        async with AsyncDBSession() as session:
            async with session.begin():
                await session.execute(
                    select(Payment)
                    .where(Payment.stripe_payment_intent_id == intent_id)
                    .with_for_update(nowait=True)
                )
        seen_status["retrieve_locked"] = True

    fake_gateway.before_retrieve = check_retrieve
    fake_gateway.mark_succeeded(fake_gateway.intent_for_payment(payment["payment_id"]).id)
    r = await client.get(
        f"/api/v1/payments/{payment['payment_id']}", headers=api_headers()
    )
    assert r.status_code == 200
    assert r.json()["status"] == "succeeded"
    assert seen_status["retrieve_locked"] is True


async def test_http_stripe_gateway_reuses_http_client():
    gateway = HttpStripeGateway(secret_key="sk_test_dummy", api_base="https://stripe.test")
    try:
        client = gateway._get_client()
        assert gateway._get_client() is client
        assert not client.is_closed
    finally:
        await gateway.aclose()
    assert client.is_closed
    replacement = gateway._get_client()
    assert replacement is not client
    await gateway.aclose()


async def test_payment_stripe_error_does_not_credit(client, fake_gateway, api_headers):
    fake_gateway.next_error = StripeError("card_error", "Bad amount", 400)
    r = await client.post(
        "/api/v1/payments",
        json={"amount": "10.00", "currency": "USD"},
        headers=api_headers("buyer-1", "err-key"),
    )
    assert r.status_code == 400
    assert r.json()["detail"]["code"] == "card_error"
    r = await client.get("/api/v1/wallet", headers=api_headers())
    assert dec(r.json()["balance"]) == Decimal("0")


async def test_webhook_signature_unknown_event_and_isolation(
    client, fake_gateway, api_headers
):
    payment = await create_topup(client, api_headers, "10.00", idempotency_key="sig-1")
    intent = fake_gateway.intent_for_payment(payment["payment_id"])

    body = b'{"id":"evt_bad","type":"payment_intent.succeeded","data":{"object":{}}}'
    r = await client.post(
        "/api/v1/webhooks/stripe",
        content=body,
        headers={"Stripe-Signature": "t=1,v1=bad"},
    )
    assert r.status_code == 400

    event = {
        "id": "evt_unknown",
        "type": "customer.created",
        "data": {"object": {"id": "cus_1"}},
    }
    r = await post_stripe_event(client, event)
    assert r.status_code == 200

    # another customer cannot see payment/order
    r = await client.get(
        f"/api/v1/payments/{payment['payment_id']}", headers=api_headers("buyer-2")
    )
    assert r.status_code == 404
    r = await client.get("/api/v1/wallet", headers=api_headers("buyer-2"))
    assert dec(r.json()["balance"]) == Decimal("0")


async def test_insufficient_funds_and_duplicate_pay(
    client, fake_gateway, api_headers
):
    r = await client.post(
        "/api/v1/orders",
        json={"amount": "10.00", "currency": "USD", "description": "order"},
        headers=api_headers(),
    )
    assert r.status_code == 201
    order_id = r.json()["order_id"]
    r = await client.post(f"/api/v1/orders/{order_id}/pay", headers=api_headers())
    assert r.status_code == 402
    assert r.json()["detail"]["code"] == "insufficient_funds"
    r = await client.get(f"/api/v1/orders/{order_id}", headers=api_headers())
    assert r.json()["status"] == "awaiting_payment"
    r = await client.get("/api/v1/wallet/transactions", headers=api_headers())
    assert r.json()["items"] == []

    await fund_wallet(client, fake_gateway, api_headers, "25.00")
    r1, r2 = await asyncio.gather(
        client.post(f"/api/v1/orders/{order_id}/pay", headers=api_headers()),
        client.post(f"/api/v1/orders/{order_id}/pay", headers=api_headers()),
    )
    assert r1.status_code == 200 and r2.status_code == 200
    assert r1.json()["status"] == "paid" and r2.json()["status"] == "paid"
    assert sorted(r.json()["idempotent"] for r in (r1, r2)) == [False, True]
    assert dec(r1.json()["wallet_balance"]) == Decimal("15.00")
    r = await client.get("/api/v1/wallet/transactions", headers=api_headers())
    kinds = [i["kind"] for i in r.json()["items"]]
    assert kinds.count("order_payment") == 1
    assert kinds.count("topup") == 1


async def test_concurrent_two_orders_one_balance(client, fake_gateway, api_headers):
    await fund_wallet(client, fake_gateway, api_headers, "100.00", idempotency_key="fund-100")
    orders = []
    for i in range(2):
        r = await client.post(
            "/api/v1/orders",
            json={"amount": "80.00", "currency": "USD", "description": f"order-{i}"},
            headers=api_headers(),
        )
        orders.append(r.json()["order_id"])

    responses = await asyncio.gather(
        *[client.post(f"/api/v1/orders/{oid}/pay", headers=api_headers()) for oid in orders]
    )
    codes = sorted(r.status_code for r in responses)
    assert codes == [200, 402]
    failed = next(r for r in responses if r.status_code == 402)
    assert failed.json()["detail"]["code"] == "insufficient_funds"

    r = await client.get("/api/v1/wallet", headers=api_headers())
    assert dec(r.json()["balance"]) == Decimal("20.00")
    r = await client.get("/api/v1/wallet/transactions", headers=api_headers())
    items = r.json()["items"]
    assert [i["kind"] for i in items].count("order_payment") == 1
    assert [i["kind"] for i in items].count("topup") == 1

    statuses = []
    for oid in orders:
        rr = await client.get(f"/api/v1/orders/{oid}", headers=api_headers())
        statuses.append(rr.json()["status"])
    assert sorted(statuses) == ["awaiting_payment", "paid"]

    # top up the remaining amount and pay the second order
    await fund_wallet(client, fake_gateway, api_headers, "60.00", idempotency_key="fund-60")
    unpaid = orders[statuses.index("awaiting_payment")]
    r = await client.post(f"/api/v1/orders/{unpaid}/pay", headers=api_headers())
    assert r.status_code == 200
    assert dec(r.json()["wallet_balance"]) == Decimal("0")


async def test_duplicate_cancel_returns_money_once(
    client, fake_gateway, api_headers
):
    await fund_wallet(client, fake_gateway, api_headers, "100.00", idempotency_key="fund-cancel")
    r = await client.post(
        "/api/v1/orders",
        json={"amount": "80.00", "currency": "USD"},
        headers=api_headers(),
    )
    order_id = r.json()["order_id"]
    r = await client.post(f"/api/v1/orders/{order_id}/pay", headers=api_headers())
    assert r.status_code == 200
    assert dec(r.json()["wallet_balance"]) == Decimal("20.00")

    responses = await asyncio.gather(
        client.post(
            f"/api/v1/orders/{order_id}/cancel",
            headers=api_headers(idempotency_key="cancel-key-1"),
        ),
        client.post(
            f"/api/v1/orders/{order_id}/cancel",
            headers=api_headers(idempotency_key="cancel-key-2"),
        ),
    )
    assert all(r.status_code == 200 for r in responses)
    assert all(r.json()["status"] == "cancelled" for r in responses)
    assert all(dec(r.json()["refunded_amount"]) == Decimal("80.00") for r in responses)
    assert sorted(r.json()["idempotent"] for r in responses) == [False, True]

    r = await client.post(
        f"/api/v1/orders/{order_id}/cancel",
        headers=api_headers(idempotency_key="cancel-key-3"),
    )
    assert r.status_code == 200
    assert r.json()["status"] == "cancelled"
    assert r.json()["idempotent"] is True
    r = await client.get("/api/v1/wallet", headers=api_headers())
    assert dec(r.json()["balance"]) == Decimal("100.00")
    r = await client.get("/api/v1/wallet/transactions", headers=api_headers())
    items = r.json()["items"]
    assert [i["kind"] for i in items].count("order_refund") == 1

    # refunded money is spendable
    r = await client.post(
        "/api/v1/orders",
        json={"amount": "60.00", "currency": "USD"},
        headers=api_headers(),
    )
    order2 = r.json()["order_id"]
    r = await client.post(f"/api/v1/orders/{order2}/pay", headers=api_headers())
    assert r.status_code == 200
    assert dec(r.json()["wallet_balance"]) == Decimal("40.00")


async def test_concurrent_pay_and_cancel_same_order(client, fake_gateway, api_headers):
    await fund_wallet(client, fake_gateway, api_headers, "100.00", idempotency_key="fund-race")
    initial = Decimal("100.00")

    for i in range(15):
        r = await client.post(
            "/api/v1/orders",
            json={"amount": "10.00", "currency": "USD", "description": f"race-{i}"},
            headers=api_headers(),
        )
        order_id = r.json()["order_id"]
        pay_resp, cancel_resp = await asyncio.gather(
            client.post(f"/api/v1/orders/{order_id}/pay", headers=api_headers()),
            client.post(f"/api/v1/orders/{order_id}/cancel", headers=api_headers()),
        )
        order = (
            await client.get(f"/api/v1/orders/{order_id}", headers=api_headers())
        ).json()
        wallet = (await client.get("/api/v1/wallet", headers=api_headers())).json()
        assert dec(wallet["balance"]) == initial
        assert order["status"] == "cancelled"
        assert cancel_resp.status_code == 200

        history = (
            await client.get(
                "/api/v1/wallet/transactions?limit=200", headers=api_headers()
            )
        ).json()["items"]
        refs = [item for item in history if item["reference_id"] == order_id]
        refs_kinds = sorted(item["kind"] for item in refs)

        if pay_resp.status_code == 200:
            assert pay_resp.json()["status"] == "paid"
            assert refs_kinds == ["order_payment", "order_refund"]
        else:
            assert pay_resp.status_code == 409
            assert pay_resp.json()["detail"]["code"] == "order_cancelled"
            assert refs == []

    history = (
        await client.get("/api/v1/wallet/transactions?limit=200", headers=api_headers())
    ).json()["items"]
    total = sum((dec(i["amount"]) for i in history), Decimal("0"))
    assert total == initial


async def test_cancel_unpaid_deliver_and_cross_customer(
    client, fake_gateway, api_headers
):
    r = await client.post(
        "/api/v1/orders",
        json={"amount": "5.00", "currency": "USD"},
        headers=api_headers(),
    )
    order_id = r.json()["order_id"]

    r = await client.post(f"/api/v1/orders/{order_id}/cancel", headers=api_headers())
    assert r.status_code == 200
    assert r.json()["status"] == "cancelled"
    assert dec(r.json()["refunded_amount"]) == Decimal("0")
    r = await client.post(f"/api/v1/orders/{order_id}/pay", headers=api_headers())
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "order_cancelled"
    r = await client.post(f"/api/v1/orders/{order_id}/deliver", headers=api_headers())
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "order_cancelled"

    await fund_wallet(client, fake_gateway, api_headers, "20.00", idempotency_key="fund-deliver")
    r = await client.post(
        "/api/v1/orders",
        json={"amount": "5.00", "currency": "USD"},
        headers=api_headers(),
    )
    order2 = r.json()["order_id"]
    r = await client.post(f"/api/v1/orders/{order2}/pay", headers=api_headers())
    assert r.status_code == 200
    r = await client.post(f"/api/v1/orders/{order2}/deliver", headers=api_headers())
    assert r.status_code == 200
    assert r.json()["status"] == "delivered"
    # repeated deliver is idempotent
    r = await client.post(f"/api/v1/orders/{order2}/deliver", headers=api_headers())
    assert r.status_code == 200
    # cancel after delivery forbidden, balance unchanged
    r = await client.post(f"/api/v1/orders/{order2}/cancel", headers=api_headers())
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "order_delivered"
    r = await client.get("/api/v1/wallet", headers=api_headers())
    assert dec(r.json()["balance"]) == Decimal("15.00")

    r = await client.get(
        f"/api/v1/orders/{order2}", headers=api_headers("other-buyer")
    )
    assert r.status_code == 404
    r = await client.post(
        f"/api/v1/orders/{order2}/pay", headers=api_headers("other-buyer")
    )
    assert r.status_code == 404

