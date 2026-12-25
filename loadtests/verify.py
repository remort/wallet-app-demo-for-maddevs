#!/usr/bin/env python3
"""Verify financial invariants for load-test customers after a k6 run."""

import argparse
import os
import sys
from decimal import Decimal

from seed import clean, connect, validate_prefix  # noqa: F401  (clean not used, keeps single DB helper)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", default=os.environ.get("LOAD_PREFIX", "loadtest"))
    args = parser.parse_args()
    validate_prefix(args.prefix)
    pattern = f"{args.prefix}-%"

    conn = connect()
    failures: list[str] = []
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT w.id, w.customer_id, w.balance, COALESCE(SUM(t.amount), 0) AS tx_total
                FROM wallets w
                LEFT JOIN wallet_transactions t ON t.wallet_id = w.id
                WHERE w.customer_id LIKE %s
                GROUP BY w.id, w.customer_id, w.balance
                ORDER BY w.id
                """,
                (pattern,),
            )
            wallets = cur.fetchall()
            total_balance = sum((row[2] for row in wallets), Decimal("0"))
            total_tx = sum((row[3] for row in wallets), Decimal("0"))

            for _wid, customer_id, balance, tx_total in wallets:
                if balance < 0:
                    failures.append(f"{customer_id}: negative balance {balance}")
                if balance != tx_total:
                    failures.append(
                        f"{customer_id}: balance {balance} != sum(transactions) {tx_total}"
                    )

            cur.execute(
                """
                SELECT w.customer_id, t.kind, t.reference_id, COUNT(*)
                FROM wallet_transactions t
                JOIN wallets w ON w.id = t.wallet_id
                WHERE w.customer_id LIKE %s
                GROUP BY w.customer_id, t.kind, t.reference_id
                HAVING COUNT(*) > 1
                """,
                (pattern,),
            )
            duplicates = cur.fetchall()
            for customer_id, kind, reference_id, count in duplicates:
                failures.append(
                    f"{customer_id}: duplicate {kind} reference={reference_id} count={count}"
                )

            cur.execute(
                """
                SELECT status, COUNT(*) FROM orders
                WHERE customer_id LIKE %s
                GROUP BY status ORDER BY status
                """,
                (pattern,),
            )
            order_counts = dict(cur.fetchall())

            cur.execute(
                """
                SELECT status, COUNT(*) FROM payments
                WHERE customer_id LIKE %s
                GROUP BY status ORDER BY status
                """,
                (pattern,),
            )
            payment_counts = dict(cur.fetchall())

            # Every succeeded load-test payment must have exactly one topup transaction.
            cur.execute(
                """
                SELECT p.payment_id, COUNT(t.id)
                FROM payments p
                JOIN wallets w
                  ON w.customer_id = p.customer_id AND w.currency = p.currency
                LEFT JOIN wallet_transactions t
                  ON t.wallet_id = w.id
                 AND t.kind = 'topup'
                 AND t.reference_id = p.payment_id
                WHERE p.customer_id LIKE %s AND p.status = 'SUCCEEDED'
                GROUP BY p.payment_id
                HAVING COUNT(t.id) <> 1
                """,
                (pattern,),
            )
            bad_topups = cur.fetchall()
            for payment_id, count in bad_topups:
                failures.append(
                    f"payment {payment_id}: succeeded but topup transactions={count}"
                )

            cur.execute(
                """
                SELECT COUNT(*) FROM stripe_webhook_events
                WHERE payment_id IN (
                    SELECT payment_id FROM payments WHERE customer_id LIKE %s
                )
                """,
                (pattern,),
            )
            webhook_events = cur.fetchone()[0]

        print(
            f"Load-test prefix={args.prefix!r}: wallets={len(wallets)}, "
            f"balance={total_balance}, transactions_sum={total_tx}, "
            f"webhooks={webhook_events}"
        )
        print(f"Orders by status: {order_counts}")
        print(f"Payments by status: {payment_counts}")
        if failures:
            print(f"FAILED: {len(failures)} invariant violation(s):", file=sys.stderr)
            for failure in failures[:20]:
                print(f"  - {failure}", file=sys.stderr)
            if len(failures) > 20:
                print(f"  ... and {len(failures) - 20} more", file=sys.stderr)
            return 1
        print("OK: balance == sum(transactions), no duplicates, topups consistent.")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
