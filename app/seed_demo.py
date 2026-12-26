#!/usr/bin/env python3
"""Reset and seed demo data for the main UI scenario.

Creates one buyer with a $100 balance, two $80 orders awaiting payment, and a
small payment history (succeeded, failed, pending) so the demo page shows the
main flow immediately.
"""

import argparse
import asyncio
import os
import re
import sys
import uuid
from decimal import Decimal
from pathlib import Path

import psycopg2
from sqlalchemy.engine import make_url

from app.integrations.stripe_gateway import HttpStripeGateway, StripeError


def load_database_url() -> str:
    url = os.environ.get("DATABASE_URL")
    if not url:
        env_path = Path(__file__).resolve().parents[1] / ".env"
        if env_path.exists():
            for line in env_path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                if key.strip() == "DATABASE_URL":
                    url = value.strip().strip('"').strip("'")
                    break
    if not url:
        raise SystemExit("DATABASE_URL is not set (environment or .env)")
    return url


def connect():
    url = make_url(load_database_url())
    return psycopg2.connect(
        dbname=url.database,
        user=url.username,
        password=url.password,
        host=url.host or "localhost",
        port=url.port or 5432,
    )


def validate_customer(customer_id: str) -> None:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", customer_id):
        raise SystemExit("customer must be 1..64 chars using [A-Za-z0-9_-]")


async def create_pending_intent(customer_id: str, payment_id: str):
    gateway = HttpStripeGateway()
    try:
        intent = await gateway.create_payment_intent(
            amount_minor=2500,
            currency="USD",
            metadata={"payment_id": payment_id, "customer_id": customer_id},
            idempotency_key=f"seed-demo-topup:{payment_id}",
            description="Demo: ожидает подтверждения",
        )
        return intent if intent.client_secret else None
    except StripeError as exc:
        print(
            f"Warning: pending demo top-up skipped ({exc.code}: {exc.message})",
            file=sys.stderr,
        )
        return None
    finally:
        await gateway.aclose()


def seed(conn, customer_id: str, payment_ids: list[str], pending_intent) -> None:
    order_ids = [str(uuid.uuid4()) for _ in range(2)]
    balance = Decimal("100.00")

    with conn.cursor() as cur:
        cur.execute(
            "DELETE FROM stripe_webhook_events WHERE payment_id IN "
            "(SELECT payment_id FROM payments WHERE customer_id = %s)",
            (customer_id,),
        )
        cur.execute(
            "DELETE FROM wallet_transactions WHERE wallet_id IN "
            "(SELECT id FROM wallets WHERE customer_id = %s)",
            (customer_id,),
        )
        cur.execute("DELETE FROM payments WHERE customer_id = %s", (customer_id,))
        cur.execute("DELETE FROM orders WHERE customer_id = %s", (customer_id,))
        cur.execute("DELETE FROM wallets WHERE customer_id = %s", (customer_id,))

        cur.execute(
            """
            INSERT INTO wallets (customer_id, currency, balance)
            VALUES (%s, 'USD', %s)
            RETURNING id
            """,
            (customer_id, balance),
        )
        wallet_id = cur.fetchone()[0]

        cur.execute(
            """
            INSERT INTO payments (
                payment_id, customer_id, amount, currency, description,
                idempotency_key, status, stripe_payment_intent_id,
                stripe_client_secret, failure_code, failure_message,
                created_at, processed_at
            )
            VALUES (
                %s, %s, %s, 'USD', %s, %s, 'SUCCEEDED',
                NULL, NULL, NULL, NULL,
                NOW() - INTERVAL '10 minutes', NOW() - INTERVAL '10 minutes'
            )
            """,
            (
                payment_ids[0],
                customer_id,
                balance,
                "Demo: стартовое пополнение",
                "seed-demo-topup-succeeded",
            ),
        )
        cur.execute(
            """
            INSERT INTO payments (
                payment_id, customer_id, amount, currency, description,
                idempotency_key, status, stripe_payment_intent_id,
                stripe_client_secret, failure_code, failure_message,
                created_at, processed_at
            )
            VALUES (
                %s, %s, 35.00, 'USD', %s, %s, 'FAILED',
                NULL, NULL, 'generic_decline', 'Demo: карта отклонена банком',
                NOW() - INTERVAL '5 minutes', NOW() - INTERVAL '5 minutes'
            )
            """,
            (
                payment_ids[1],
                customer_id,
                "Demo: отклонённая карта",
                "seed-demo-topup-failed",
            ),
        )
        if pending_intent is not None:
            cur.execute(
                """
                INSERT INTO payments (
                    payment_id, customer_id, amount, currency, description,
                    idempotency_key, status, stripe_payment_intent_id,
                    stripe_client_secret, failure_code, failure_message,
                    created_at, processed_at
                )
                VALUES (
                    %s, %s, 25.00, 'USD', %s, %s, 'PENDING',
                    %s, %s, NULL, NULL,
                    NOW() - INTERVAL '2 minutes', NULL
                )
                """,
                (
                    payment_ids[2],
                    customer_id,
                    "Demo: ожидает подтверждения",
                    "seed-demo-topup-pending",
                    pending_intent.id,
                    pending_intent.client_secret,
                ),
            )
        cur.execute(
            """
            INSERT INTO wallet_transactions (
                wallet_id, kind, amount, balance_after, reference_id,
                description, created_at
            )
            VALUES (
                %s, 'topup', %s, %s, %s, %s, NOW() - INTERVAL '10 minutes'
            )
            """,
            (
                wallet_id,
                balance,
                balance,
                payment_ids[0],
                "Demo: стартовое пополнение",
            ),
        )
        for order_id, description in zip(
            order_ids,
            (
                "Demo: заказ A — оплатить с баланса",
                "Demo: заказ B — проверка нехватки средств и гонок",
            ),
        ):
            cur.execute(
                """
                INSERT INTO orders (
                    order_id, customer_id, amount, currency, description, status
                )
                VALUES (%s, %s, 80.00, 'USD', %s, 'awaiting_payment')
                """,
                (order_id, customer_id, description),
            )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--customer", default="buyer-demo")
    args = parser.parse_args()
    validate_customer(args.customer)

    payment_ids = [str(uuid.uuid4()) for _ in range(3)]
    pending_intent = asyncio.run(create_pending_intent(args.customer, payment_ids[2]))

    conn = connect()
    try:
        with conn:
            seed(conn, args.customer, payment_ids, pending_intent)
    finally:
        conn.close()

    payment_states = "succeeded/failed/pending" if pending_intent else "succeeded/failed"
    print(
        f"Seeded demo buyer {args.customer!r}: balance 100.00 USD, "
        f"2 orders for 80.00 USD, payments: {payment_states}."
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"seed failed: {exc}", file=sys.stderr)
        raise
