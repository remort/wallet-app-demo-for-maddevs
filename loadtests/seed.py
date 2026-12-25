#!/usr/bin/env python3
"""Seed and clean deterministic data for k6 load tests.

Creates customers `<prefix>-0 ... <prefix>-N-1` with pre-funded USD wallets and
optional sample orders. All load-test data is isolated by customer-id prefix.
"""

import argparse
import os
import sys
import uuid
from decimal import Decimal
from pathlib import Path

import psycopg2
from sqlalchemy.engine import make_url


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


def validate_prefix(prefix: str) -> None:
    if (
        not prefix
        or len(prefix) > 50
        or not all(ch.isalnum() or ch in "-_" for ch in prefix)
    ):
        raise SystemExit("prefix must be 1..50 chars using [A-Za-z0-9_-]")


def clean(conn, prefix: str) -> dict[str, int]:
    pattern = f"{prefix}-%"
    deleted: dict[str, int] = {}
    with conn.cursor() as cur:
        statements = [
            (
                "webhook_events",
                "DELETE FROM stripe_webhook_events WHERE payment_id IN "
                "(SELECT payment_id FROM payments WHERE customer_id LIKE %s)",
            ),
            (
                "wallet_transactions",
                "DELETE FROM wallet_transactions WHERE wallet_id IN "
                "(SELECT id FROM wallets WHERE customer_id LIKE %s)",
            ),
            ("payments", "DELETE FROM payments WHERE customer_id LIKE %s"),
            ("orders", "DELETE FROM orders WHERE customer_id LIKE %s"),
            ("wallets", "DELETE FROM wallets WHERE customer_id LIKE %s"),
        ]
        for name, sql in statements:
            cur.execute(sql, (pattern,))
            deleted[name] = cur.rowcount
    return deleted


def seed(
    conn,
    *,
    prefix: str,
    customers: int,
    balance: Decimal,
    sample_orders: int,
) -> None:
    with conn.cursor() as cur:
        for index in range(customers):
            customer_id = f"{prefix}-{index}"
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
                INSERT INTO wallet_transactions
                    (wallet_id, kind, amount, balance_after, reference_id, description)
                VALUES (%s, 'topup', %s, %s, %s, %s)
                """,
                (
                    wallet_id,
                    balance,
                    balance,
                    str(uuid.uuid4()),
                    "loadtest seed topup",
                ),
            )
            for order_index in range(sample_orders):
                cur.execute(
                    """
                    INSERT INTO orders
                        (order_id, customer_id, amount, currency, description, status,
                         created_at, paid_at, delivered_at)
                    VALUES (%s, %s, 1.00, 'USD', %s, 'delivered', NOW(), NOW(), NOW())
                    """,
                    (
                        str(uuid.uuid4()),
                        customer_id,
                        f"loadtest sample {order_index}",
                    ),
                )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", default=os.environ.get("LOAD_PREFIX", "loadtest"))
    parser.add_argument(
        "--customers", type=int, default=int(os.environ.get("LOAD_CUSTOMERS", "50"))
    )
    parser.add_argument(
        "--balance", default=os.environ.get("LOAD_BALANCE", "1000000.00")
    )
    parser.add_argument(
        "--orders",
        type=int,
        default=int(os.environ.get("LOAD_SAMPLE_ORDERS", "5")),
        help="number of sample delivered orders per customer",
    )
    parser.add_argument(
        "--clean-only",
        action="store_true",
        help="only remove existing data for this prefix",
    )
    args = parser.parse_args()

    validate_prefix(args.prefix)
    if args.customers < 1:
        raise SystemExit("--customers must be >= 1")
    if args.orders < 0:
        raise SystemExit("--orders must be >= 0")
    balance = Decimal(str(args.balance))
    if balance <= 0:
        raise SystemExit("--balance must be positive")

    conn = connect()
    try:
        with conn:
            deleted = clean(conn, args.prefix)
            if args.clean_only:
                print(
                    f"Cleaned prefix {args.prefix!r}: "
                    + ", ".join(f"{name}={count}" for name, count in deleted.items())
                )
                return
            seed(
                conn,
                prefix=args.prefix,
                customers=args.customers,
                balance=balance,
                sample_orders=args.orders,
            )
        print(
            f"Seeded {args.customers} customers {args.prefix}-0..{args.prefix}-{args.customers - 1} "
            f"with balance {balance} USD and {args.orders} sample orders each "
            f"(removed old: {deleted})."
        )
    finally:
        conn.close()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"seed failed: {exc}", file=sys.stderr)
        raise
