#!/usr/bin/env python3
"""Minimal Stripe PaymentIntents mock for local load tests.

Supports only the calls made by HttpStripeGateway:
  POST /v1/payment_intents
  GET  /v1/payment_intents/{id}
  GET  /health
"""

import json
import os
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

PORT = int(os.environ.get("MOCK_STRIPE_PORT", "12111"))

_lock = threading.Lock()
_intents: dict[str, dict] = {}
_idempotency: dict[str, str] = {}
_seq = 0


class MockStripeHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "MockStripe/1.0"

    def log_message(self, fmt, *args):
        # Keep logs quiet under load; use docker logs only for startup failures.
        return

    def _send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self) -> bytes:
        length = int(self.headers.get("Content-Length", "0") or 0)
        return self.rfile.read(length) if length else b""

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/health":
            self._send_json(200, {"status": "ok"})
            return

        prefix = "/v1/payment_intents/"
        if parsed.path.startswith(prefix):
            intent_id = parsed.path[len(prefix) :]
            with _lock:
                intent = _intents.get(intent_id)
            if intent is None:
                self._send_json(
                    404,
                    {
                        "error": {
                            "type": "invalid_request_error",
                            "code": "resource_missing",
                            "message": f"No such payment_intent: {intent_id}",
                        }
                    },
                )
                return
            self._send_json(200, intent)
            return

        self._send_json(
            404,
            {
                "error": {
                    "type": "invalid_request_error",
                    "code": "not_found",
                    "message": "Unknown mock Stripe endpoint",
                }
            },
        )

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path != "/v1/payment_intents":
            self._send_json(
                404,
                {
                    "error": {
                        "type": "invalid_request_error",
                        "code": "not_found",
                        "message": "Unknown mock Stripe endpoint",
                    }
                },
            )
            return

        raw = self._read_body().decode("utf-8", errors="replace")
        content_type = self.headers.get("Content-Type", "")
        if "application/json" in content_type:
            try:
                data = json.loads(raw or "{}")
            except json.JSONDecodeError:
                data = {}
        else:
            parsed_qs = parse_qs(raw, keep_blank_values=True)
            data = {key: values[-1] if values else "" for key, values in parsed_qs.items()}

        idempotency_key = self.headers.get("Idempotency-Key")
        intent = None
        with _lock:
            global _seq
            if idempotency_key and idempotency_key in _idempotency:
                intent = _intents[_idempotency[idempotency_key]]
            if intent is None:
                _seq += 1
                intent_id = f"pi_load_{_seq}"
                metadata = {}
                for key, value in data.items():
                    if key.startswith("metadata[") and key.endswith("]"):
                        metadata[key[len("metadata[") : -1]] = value
                intent = {
                    "id": intent_id,
                    "object": "payment_intent",
                    "amount": int(data.get("amount", 0) or 0),
                    "currency": data.get("currency", "usd"),
                    "client_secret": f"{intent_id}_secret_{secrets.token_hex(8)}",
                    "status": "requires_payment_method",
                    "metadata": metadata,
                    "last_payment_error": None,
                }
                _intents[intent_id] = intent
                if idempotency_key:
                    _idempotency[idempotency_key] = intent_id

        self._send_json(200, intent)


class MockStripeServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


if __name__ == "__main__":
    server = MockStripeServer(("0.0.0.0", PORT), MockStripeHandler)
    print(f"Mock Stripe listening on 0.0.0.0:{PORT}", flush=True)
    server.serve_forever()
